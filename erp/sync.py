"""雲端同步：把資料庫放到雲端硬碟資料夾（Google Drive／Dropbox／OneDrive／iCloud Drive），讓別的辦公室看得到。

不需要架伺服器，也不需要帳號金鑰：雲端硬碟的桌面程式會負責上傳下載，這裡只負責「複製檔案」。

角色（存在程式資料夾的 config.json，不會被雲端的資料庫覆蓋）：
- off     不同步（預設）
- editor  編輯端：啟動時如果雲端版本比較新就先下載；之後每次修改資料，幾秒內自動上傳一份到雲端資料夾
- viewer  檢視端：啟動時下載雲端版本覆蓋本機，只能看不能改；每分鐘檢查一次，有新版本就自動更新

雲端資料夾內容：
- erp.db         資料庫快照（用 SQLite backup API 產生，寫完才改名，不會傳到一半的檔案）
- erp-sync.json  版本資訊（上傳時間、上傳的電腦）
同一時間只應該有一台電腦是 editor，否則後上傳的會蓋掉先上傳的。
"""
from __future__ import annotations

import datetime as _dt
import glob
import json
import os
import shutil
import socket
import sqlite3
import threading
import time

APP_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CONFIG_PATH = os.environ.get("ERP_CONFIG", os.path.join(APP_DIR, "config.json"))
DB_NAME = "erp.db"
META_NAME = "erp-sync.json"


def _now() -> str:
    return _dt.datetime.now().isoformat(timespec="seconds")


def load_config() -> dict:
    cfg = {"role": "off", "cloud_dir": "", "last_sync": "", "last_sync_version": "", "last_error": ""}
    if os.path.exists(CONFIG_PATH):
        try:
            with open(CONFIG_PATH, encoding="utf-8") as f:
                cfg.update(json.load(f))
        except Exception:  # noqa
            pass
    return cfg


def save_config(cfg: dict) -> None:
    tmp = CONFIG_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=2)
    os.replace(tmp, CONFIG_PATH)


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


def cloud_meta(cfg: dict) -> dict | None:
    d = cfg.get("cloud_dir")
    if not d:
        return None
    p = os.path.join(d, META_NAME)
    if not os.path.exists(p) or not os.path.exists(os.path.join(d, DB_NAME)):
        return None
    try:
        with open(p, encoding="utf-8") as f:
            return json.load(f)
    except Exception:  # noqa
        return None


def _check_sqlite(path: str) -> None:
    c = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    try:
        r = c.execute("PRAGMA quick_check").fetchone()[0]
        if r != "ok":
            raise ValueError(f"雲端的資料庫檔案有問題：{r}")
        c.execute("SELECT COUNT(*) FROM entries").fetchone()
    finally:
        c.close()


def pull(cfg: dict, local_db: str) -> dict:
    """雲端 → 本機（覆蓋）。覆蓋前先把本機檔案備份到 data/backups。呼叫前要先關閉資料庫連線。"""
    meta = cloud_meta(cfg)
    if not meta:
        raise ValueError("雲端資料夾裡還沒有資料庫（erp.db／erp-sync.json）")
    src = os.path.join(cfg["cloud_dir"], DB_NAME)
    tmp = local_db + ".download"
    shutil.copy2(src, tmp)
    _check_sqlite(tmp)
    if os.path.exists(local_db):
        bdir = os.path.join(os.path.dirname(local_db), "backups")
        os.makedirs(bdir, exist_ok=True)
        shutil.copy2(local_db, os.path.join(bdir, f"erp_{_dt.datetime.now():%Y%m%d_%H%M%S}_before_pull.db"))
        _prune_backups(bdir)
    for ext in ("-wal", "-shm", "-journal"):
        if os.path.exists(local_db + ext):
            os.remove(local_db + ext)
    os.replace(tmp, local_db)
    cfg.update(last_sync=_now(), last_sync_version=meta.get("version", ""), last_error="")
    save_config(cfg)
    return meta


def push(cfg: dict, conn: sqlite3.Connection) -> dict:
    """本機 → 雲端：先寫到暫存檔，完成後才改名，雲端硬碟不會同步到寫一半的檔案。"""
    d = cfg.get("cloud_dir")
    if not d or not os.path.isdir(d):
        raise ValueError(f"找不到雲端資料夾：{d}")
    tmp = os.path.join(d, DB_NAME + ".uploading")
    if os.path.exists(tmp):
        os.remove(tmp)
    dst = sqlite3.connect(tmp)
    try:
        conn.backup(dst)
    finally:
        dst.close()
    os.replace(tmp, os.path.join(d, DB_NAME))
    meta = {"version": _dt.datetime.now().strftime("%Y%m%d%H%M%S%f"), "updated_at": _now(),
            "host": socket.gethostname()}
    mtmp = os.path.join(d, META_NAME + ".tmp")
    with open(mtmp, "w", encoding="utf-8") as f:
        json.dump(meta, f, ensure_ascii=False, indent=2)
    os.replace(mtmp, os.path.join(d, META_NAME))
    cfg.update(last_sync=meta["updated_at"], last_sync_version=meta["version"], last_error="")
    save_config(cfg)
    return meta


def _prune_backups(bdir: str, keep: int = 60) -> None:
    files = sorted(glob.glob(os.path.join(bdir, "erp_*.db")))
    for f in files[:-keep]:
        try:
            os.remove(f)
        except OSError:
            pass


def cloud_is_newer(cfg: dict) -> bool:
    meta = cloud_meta(cfg)
    return bool(meta and meta.get("version", "") > (cfg.get("last_sync_version") or ""))


def startup(local_db: str) -> str:
    """啟動時（資料庫連線打開前）呼叫。回傳要顯示的訊息。"""
    cfg = load_config()
    role = cfg.get("role", "off")
    if role == "off" or not cfg.get("cloud_dir"):
        return ""
    try:
        if not os.path.isdir(cfg["cloud_dir"]):
            raise ValueError(f"找不到雲端資料夾 {cfg['cloud_dir']}（雲端硬碟程式有開嗎？）")
        if role == "viewer":
            if cloud_meta(cfg):
                m = pull(cfg, local_db)
                return f"檢視模式：已下載雲端資料（{m.get('updated_at', '')} 由 {m.get('host', '')} 上傳）"
            return "檢視模式：雲端資料夾裡還沒有資料，請先在編輯端上傳"
        if role == "editor" and cloud_is_newer(cfg):
            local_changed = os.path.exists(local_db) and cfg.get("last_sync") and \
                _dt.datetime.fromtimestamp(os.path.getmtime(local_db)) > _dt.datetime.fromisoformat(cfg["last_sync"]) + _dt.timedelta(seconds=5)
            if local_changed:
                cfg["last_error"] = "雲端和本機都有新的修改，這次沒有下載雲端版本；本機資料會在下次修改時上傳並覆蓋雲端。"
                save_config(cfg)
                return cfg["last_error"]
            m = pull(cfg, local_db)
            return f"已從雲端下載較新的資料（{m.get('updated_at', '')} 由 {m.get('host', '')} 上傳）"
    except Exception as e:  # noqa
        cfg["last_error"] = str(e)
        save_config(cfg)
        return "雲端同步失敗：" + str(e)
    return ""


class Worker:
    """背景執行緒：editor 有修改就上傳（延遲幾秒合併多次修改）；viewer 定期檢查雲端有沒有新版本。"""

    def __init__(self, get_conn, reopen, lock, local_db, push_delay=3, poll=60):
        self.get_conn, self.reopen, self.lock, self.local_db = get_conn, reopen, lock, local_db
        self.push_delay, self.poll = push_delay, poll
        self.dirty_at = 0.0
        self.last_poll = time.time()
        self.message = ""
        threading.Thread(target=self._run, daemon=True).start()

    def mark_dirty(self):
        self.dirty_at = time.time()

    def flush(self):
        """立即上傳（結束程式前呼叫）。"""
        cfg = load_config()
        if cfg.get("role") == "editor" and self.dirty_at:
            with self.lock:
                self._push(cfg)

    def _push(self, cfg):
        try:
            push(cfg, self.get_conn())
            self.dirty_at = 0.0
            self.message = ""
        except Exception as e:  # noqa
            cfg["last_error"] = "上傳失敗：" + str(e)
            save_config(cfg)
            self.message = cfg["last_error"]

    def _run(self):
        while True:
            time.sleep(1)
            cfg = load_config()
            role = cfg.get("role", "off")
            if role == "editor" and self.dirty_at and time.time() - self.dirty_at >= self.push_delay:
                with self.lock:
                    self._push(cfg)
            elif role == "viewer" and time.time() - self.last_poll >= self.poll:
                self.last_poll = time.time()
                try:
                    if cloud_is_newer(cfg):
                        with self.lock:
                            self.reopen(lambda: pull(cfg, self.local_db))
                        self.message = ""
                except Exception as e:  # noqa
                    self.message = "下載失敗：" + str(e)


def status(worker: Worker | None) -> dict:
    cfg = load_config()
    return {
        **cfg,
        "cloud": cloud_meta(cfg),
        "candidates": candidate_dirs(),
        "pending_upload": bool(worker and worker.dirty_at) and cfg.get("role") == "editor",
        "message": worker.message if worker else "",
        "readonly": cfg.get("role") == "viewer",
        "host": socket.gethostname(),
    }
