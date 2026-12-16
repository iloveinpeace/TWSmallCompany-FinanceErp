"""雲端同步：透過雲端硬碟資料夾（Google Drive／Dropbox／OneDrive／iCloud Drive）讓多台電腦一起用。

不需要架伺服器，也不需要帳號金鑰：雲端硬碟的桌面程式負責上傳下載，這裡只負責檔案。

做法像聊天軟體的備份：
- 每台電腦都有一份自己的資料庫（data/erp.db），平常就用這份，離線也能記帳
- 雲端資料夾放「最新的共用版本」，每次上傳版本號 +1
- 這台電腦記得自己上次同步的是第幾版，並留一份當時的資料（data/sync_base.db）
- 同步時比較兩邊：只有雲端變了就下載、只有這台變了就上傳、兩邊都變了就逐筆合併
  （merge.py），同一筆兩邊都改得不一樣才請使用者選

雲端資料夾內容：
- erp.db           最新的共用版本（用 SQLite backup API 產生，寫完才改名）
- erp-sync.json    版本資訊：版本號、檔案雜湊、上傳的電腦和使用者、時間
- devices/*.json   各台電腦「正在使用」的心跳紀錄，讓別台知道誰開著

角色（存在程式資料夾的 config.json，不會被雲端的資料庫覆蓋）：
- off     不同步
- editor  可以記帳：修改後自動上傳，也會自動下載別台的修改
- viewer  只看資料：自動下載，這台電腦不能修改
"""
from __future__ import annotations

import datetime as _dt
import glob
import hashlib
import json
import os
import shutil
import socket
import sqlite3
import threading
import time
import uuid

from . import merge

APP_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CONFIG_PATH = os.environ.get("ERP_CONFIG", os.path.join(APP_DIR, "config.json"))
DB_NAME = "erp.db"
META_NAME = "erp-sync.json"
DEVICES = "devices"
AUTO_PUSH_DELAY = 30      # 修改後停 30 秒沒再改就上傳
POLL_EVERY = 120          # 每 2 分鐘檢查雲端
HEARTBEAT_EVERY = 60
ONLINE_WINDOW = 180       # 3 分鐘內有心跳＝正在使用
_CFG_LOCK = threading.Lock()


def _now() -> str:
    return _dt.datetime.now().isoformat(timespec="seconds")


def load_config() -> dict:
    cfg = {"role": "off", "cloud_dir": "", "device_id": "", "device_name": "", "last_rev": 0,
           "last_sync_version": "", "last_sync": "", "dirty": False, "last_error": "", "conflicts": []}
    if os.path.exists(CONFIG_PATH):
        try:
            with open(CONFIG_PATH, encoding="utf-8") as f:
                cfg.update(json.load(f))
        except Exception:  # noqa
            pass
    if not cfg["device_id"]:
        cfg["device_id"] = uuid.uuid4().hex[:12]
        cfg["device_name"] = cfg["device_name"] or socket.gethostname()
        save_config(cfg)
    return cfg


def save_config(cfg: dict) -> None:
    with _CFG_LOCK:
        tmp = CONFIG_PATH + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(cfg, f, ensure_ascii=False, indent=2)
        os.replace(tmp, CONFIG_PATH)


def update_config(**kw) -> dict:
    cfg = load_config()
    cfg.update(kw)
    save_config(cfg)
    return cfg


def candidate_dirs() -> list[str]:
    """這台電腦上找得到的雲端硬碟資料夾（給設定頁建議用）。"""
    home = os.path.expanduser("~")
    out = []
    for p in sorted(glob.glob(os.path.join(home, "Library", "CloudStorage", "*"))):
        if os.path.isdir(p):
            for sub in ("我的雲端硬碟", "My Drive", ""):
                q = os.path.join(p, sub) if sub else p
                if os.path.isdir(q):
                    out.append(q)
                    break
    for p in (os.path.join(home, "Library", "Mobile Documents", "com~apple~CloudDocs"),
              os.path.join(home, "Dropbox"), os.path.join(home, "OneDrive"),
              os.path.join(home, "Google Drive"), "G:\\My Drive", "G:\\我的雲端硬碟"):
        if os.path.isdir(p) and p not in out:
            out.append(p)
    return out


def _sha256(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def cloud_meta(cfg: dict) -> dict | None:
    d = cfg.get("cloud_dir")
    if not d:
        return None
    p = os.path.join(d, META_NAME)
    if not os.path.exists(p) or not os.path.exists(os.path.join(d, DB_NAME)):
        return None
    try:
        with open(p, encoding="utf-8") as f:
            m = json.load(f)
        m.setdefault("rev", 0)
        return m
    except Exception:  # noqa
        return None


def _cloud_changed(cfg: dict, meta: dict | None) -> bool:
    if not meta:
        return False
    if meta.get("rev"):
        return int(meta["rev"]) != int(cfg.get("last_rev") or 0)
    return meta.get("version", "") != (cfg.get("last_sync_version") or "")   # 1.0 版的格式


def _check_sqlite(path: str) -> None:
    c = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    try:
        r = c.execute("PRAGMA quick_check").fetchone()[0]
        if r != "ok":
            raise ValueError(f"資料庫檔案有問題：{r}")
        c.execute("SELECT COUNT(*) FROM entries").fetchone()
    finally:
        c.close()


def _backup_dir(local_db: str) -> str:
    d = os.path.join(os.path.dirname(local_db), "backups")
    os.makedirs(d, exist_ok=True)
    return d


def backup_local(local_db: str, tag: str) -> str | None:
    if not os.path.exists(local_db):
        return None
    bdir = _backup_dir(local_db)
    dst = os.path.join(bdir, f"erp_{_dt.datetime.now():%Y%m%d_%H%M%S}_{tag}.db")
    s = sqlite3.connect(local_db)
    d = sqlite3.connect(dst)
    try:
        s.backup(d)
    finally:
        d.close()
        s.close()
    _prune_backups(bdir)
    return dst


def _prune_backups(bdir: str, keep: int = 60) -> None:
    files = sorted(glob.glob(os.path.join(bdir, "erp_*.db")))
    for f in files[:-keep]:
        try:
            os.remove(f)
        except OSError:
            pass


def base_path(local_db: str) -> str:
    return os.path.join(os.path.dirname(local_db), "sync_base.db")


def _save_base_from_file(src: str, local_db: str) -> None:
    shutil.copy2(src, base_path(local_db) + ".tmp")
    os.replace(base_path(local_db) + ".tmp", base_path(local_db))


def _save_base_from_conn(conn: sqlite3.Connection, local_db: str) -> None:
    tmp = base_path(local_db) + ".tmp"
    if os.path.exists(tmp):
        os.remove(tmp)
    d = sqlite3.connect(tmp)
    try:
        conn.backup(d)
    finally:
        d.close()
    os.replace(tmp, base_path(local_db))


def download(cfg: dict, meta: dict, dest: str) -> None:
    """把雲端資料庫複製到 dest，並確認跟版本資訊裡的雜湊一致（雲端硬碟可能還沒同步完）。"""
    src = os.path.join(cfg["cloud_dir"], DB_NAME)
    shutil.copy2(src, dest)
    if meta.get("sha256") and _sha256(dest) != meta["sha256"]:
        os.remove(dest)
        raise ValueError("雲端硬碟還在同步最新的檔案，請過一下再試")
    _check_sqlite(dest)


def replace_local(local_db: str, src: str, tag: str) -> None:
    """用 src 取代本機資料庫（先備份）。呼叫前要先關閉資料庫連線。"""
    backup_local(local_db, tag)
    for ext in ("-wal", "-shm", "-journal"):
        if os.path.exists(local_db + ext):
            os.remove(local_db + ext)
    os.replace(src, local_db)


def upload(cfg: dict, conn: sqlite3.Connection, user: str = "", expect_rev: int | None = None) -> dict:
    """本機 → 雲端：寫到暫存檔，完成後才改名，雲端硬碟不會同步到寫一半的檔案。"""
    d = cfg.get("cloud_dir")
    if not d or not os.path.isdir(d):
        raise ValueError(f"找不到雲端資料夾：{d}（雲端硬碟程式有開嗎？）")
    old = cloud_meta(cfg)
    if expect_rev is not None and old and int(old.get("rev") or 0) != expect_rev:
        raise _Retry()
    tmp = os.path.join(d, DB_NAME + ".uploading")
    if os.path.exists(tmp):
        os.remove(tmp)
    dst = sqlite3.connect(tmp)
    try:
        conn.backup(dst)
    finally:
        dst.close()
    sha = _sha256(tmp)
    os.replace(tmp, os.path.join(d, DB_NAME))
    rev = int((old or {}).get("rev") or 0) + 1
    meta = {"format": 2, "rev": rev, "sha256": sha, "updated_at": _now(), "host": cfg.get("device_name") or socket.gethostname(),
            "device_id": cfg.get("device_id"), "user": user,
            "version": _dt.datetime.now().strftime("%Y%m%d%H%M%S%f")}   # version：給 1.0 版辨識用
    mtmp = os.path.join(d, META_NAME + ".tmp")
    with open(mtmp, "w", encoding="utf-8") as f:
        json.dump(meta, f, ensure_ascii=False, indent=2)
    os.replace(mtmp, os.path.join(d, META_NAME))
    return meta


class _Retry(Exception):
    pass


# ---------------------------------------------------------------- 「正在使用」心跳

def heartbeat(cfg: dict, user: str = "", leaving: bool = False) -> None:
    d = cfg.get("cloud_dir")
    if cfg.get("role") == "off" or not d or not os.path.isdir(d):
        return
    folder = os.path.join(d, DEVICES)
    os.makedirs(folder, exist_ok=True)
    p = os.path.join(folder, f"{cfg['device_id']}.json")
    if leaving:
        try:
            os.remove(p)
        except OSError:
            pass
        return
    tmp = p + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump({"device_id": cfg["device_id"], "device_name": cfg.get("device_name"), "user": user,
                   "role": cfg.get("role"), "seen": time.time(), "seen_at": _now()}, f, ensure_ascii=False)
    os.replace(tmp, p)


def others_online(cfg: dict) -> list[dict]:
    d = cfg.get("cloud_dir")
    if not d:
        return []
    out = []
    for p in glob.glob(os.path.join(d, DEVICES, "*.json")):
        try:
            with open(p, encoding="utf-8") as f:
                x = json.load(f)
        except Exception:  # noqa
            continue
        if x.get("device_id") != cfg.get("device_id") and time.time() - float(x.get("seen", 0)) < ONLINE_WINDOW:
            out.append(x)
    return out


# ---------------------------------------------------------------- 同步

class Syncer:
    """一次同步的完整流程。get_conn／reopen 由伺服器提供；所有動作都要在 lock 裡做。"""

    def __init__(self, get_conn, reopen, lock, local_db):
        self.get_conn, self.reopen, self.lock, self.local_db = get_conn, reopen, lock, local_db
        self.state = "idle"          # idle / syncing / conflict / error
        self.message = ""
        self.data_rev = 0            # 本機資料被下載或合併換掉時 +1，前端看到就重新整理
        self.dirty_at = 0.0
        self.user = ""
        self.last_result = ""

    def mark_dirty(self):
        cfg = load_config()
        if cfg.get("role") == "editor":
            self.dirty_at = time.time()
            if not cfg.get("dirty"):
                update_config(dirty=True)

    def sync(self, user: str = "", choices: dict | None = None, mode: str = "auto") -> dict:
        """mode：auto 自動判斷／push 強制上傳（覆蓋雲端）／pull 強制下載（覆蓋本機）。"""
        with self.lock:
            cfg = load_config()
            if cfg.get("role") == "off" or not cfg.get("cloud_dir"):
                return self._result("off", "雲端同步沒有開啟")
            if not os.path.isdir(cfg["cloud_dir"]):
                return self._fail(f"找不到雲端資料夾 {cfg['cloud_dir']}（雲端硬碟程式有開嗎？）")
            self.state = "syncing"
            try:
                for _ in range(3):
                    try:
                        return self._sync(cfg, user or self.user, choices, mode)
                    except _Retry:
                        cfg = load_config()
                        continue
                return self._fail("雲端一直有新的版本進來，請稍後再按一次同步")
            except ValueError as e:
                return self._fail(str(e))
            except Exception as e:  # noqa
                return self._fail(f"同步失敗：{e}")

    def _sync(self, cfg, user, choices, mode):
        meta = cloud_meta(cfg)
        role = cfg["role"]
        changed = _cloud_changed(cfg, meta)
        dirty = bool(cfg.get("dirty")) and role == "editor"
        conn = self.get_conn()
        if mode == "push" or (not meta and role == "editor"):
            if meta:   # 強制上傳：雲端原本那份先備份到這台電腦
                shutil.copy2(os.path.join(cfg["cloud_dir"], DB_NAME), os.path.join(
                    _backup_dir(self.local_db), f"erp_{_dt.datetime.now():%Y%m%d_%H%M%S}_cloud_before_force_push.db"))
            m = upload(cfg, conn, user)
            return self._after_upload(cfg, m, "已上傳到雲端")
        if not meta:
            return self._result("idle", "雲端資料夾裡還沒有資料，請先在可以記帳的電腦上傳")
        if mode == "pull" or (changed and not dirty):
            tmp = self.local_db + ".download"
            download(cfg, meta, tmp)
            self.reopen(lambda: replace_local(self.local_db, tmp, "before_pull"))
            _save_base_from_conn(self.get_conn(), self.local_db)
            update_config(last_rev=int(meta.get("rev") or 0), last_sync_version=meta.get("version", ""),
                          last_sync=_now(), dirty=False, last_error="", conflicts=[])
            self.data_rev += 1
            return self._result("idle", f"已下載 {meta.get('host', '')} 在 {meta.get('updated_at', '').replace('T', ' ')} 上傳的資料")
        if dirty and not changed:
            m = upload(cfg, conn, user, expect_rev=int(meta.get("rev") or 0))
            return self._after_upload(cfg, m, "已上傳到雲端")
        if not dirty and not changed:
            update_config(last_error="", conflicts=[])
            return self._result("idle", "已是最新")
        # 兩邊都有修改：合併
        tmp = self.local_db + ".merge"
        download(cfg, meta, tmp)
        from . import db
        mc = db.connect(tmp)
        try:
            db.init_db(mc, tmp)     # 雲端如果是舊版結構，先升級
        finally:
            mc.close()
        base = base_path(self.local_db)
        res = merge.merge(base if os.path.exists(base) else None, conn, tmp, choices)
        if res["conflicts"]:
            os.remove(tmp)
            update_config(conflicts=res["conflicts"], last_error="")
            self.state = "conflict"
            self.message = f"這台電腦和 {meta.get('host', '別台電腦')} 改到同一筆資料，請選要保留哪一邊"
            return {**self.status(), "conflicts": res["conflicts"]}
        self.reopen(lambda: replace_local(self.local_db, tmp, "before_merge"))
        m = upload(cfg, self.get_conn(), user, expect_rev=int(meta.get("rev") or 0))
        n = sum(res["applied"].values())
        return self._after_upload(cfg, m, f"已合併 {meta.get('host', '別台電腦')} 的修改和這台的 {n} 筆修改", reloaded=True)

    def _after_upload(self, cfg, meta, msg, reloaded=False):
        _save_base_from_conn(self.get_conn(), self.local_db)
        update_config(last_rev=meta["rev"], last_sync_version=meta["version"], last_sync=_now(),
                      dirty=False, last_error="", conflicts=[])
        self.dirty_at = 0.0
        if reloaded:
            self.data_rev += 1
        return self._result("idle", msg)

    def _result(self, state, msg):
        self.state, self.message = state, msg
        self.last_result = msg
        return self.status()

    def _fail(self, msg):
        update_config(last_error=msg)
        self.state, self.message = "error", msg
        return self.status()

    def status(self) -> dict:
        cfg = load_config()
        meta = cloud_meta(cfg) if cfg.get("role") != "off" else None
        return {
            "role": cfg.get("role"), "cloud_dir": cfg.get("cloud_dir"), "device_name": cfg.get("device_name"),
            "device_id": cfg.get("device_id"), "readonly": cfg.get("role") == "viewer",
            "state": "conflict" if cfg.get("conflicts") else self.state,
            "message": self.message, "last_error": cfg.get("last_error", ""),
            "last_sync": cfg.get("last_sync", ""), "dirty": bool(cfg.get("dirty")),
            "cloud": meta, "cloud_newer": _cloud_changed(cfg, meta),
            "conflicts": cfg.get("conflicts", []),
            "others": others_online(cfg) if cfg.get("role") != "off" else [],
            "data_rev": self.data_rev,
            "candidates": candidate_dirs(),
            "host": socket.gethostname(),
        }


class Worker:
    """背景執行緒：修改後自動上傳、定期檢查雲端、送出「正在使用」心跳。"""

    def __init__(self, syncer: Syncer):
        self.s = syncer
        self.last_poll = time.time()
        self.last_beat = 0.0
        self.stop = False
        threading.Thread(target=self._run, daemon=True).start()

    def _run(self):
        while not self.stop:
            time.sleep(1)
            try:
                cfg = load_config()
                if cfg.get("role") == "off" or not cfg.get("cloud_dir"):
                    continue
                now = time.time()
                if now - self.last_beat >= HEARTBEAT_EVERY:
                    self.last_beat = now
                    heartbeat(cfg, self.s.user)
                if cfg.get("conflicts"):
                    continue          # 等使用者處理衝突
                due_push = cfg.get("dirty") and self.s.dirty_at and now - self.s.dirty_at >= AUTO_PUSH_DELAY
                due_poll = now - self.last_poll >= POLL_EVERY
                if due_push or due_poll:
                    self.last_poll = now
                    self.s.sync()
            except Exception as e:  # noqa
                self.s.message = f"背景同步發生錯誤：{e}"

    def flush(self):
        """結束程式前：有還沒上傳的修改就先同步，再移除「正在使用」紀錄。"""
        cfg = load_config()
        if cfg.get("role") == "off":
            return
        if cfg.get("dirty") and not cfg.get("conflicts"):
            self.s.sync()
        try:
            heartbeat(load_config(), leaving=True)
        except OSError:
            pass
