"""啟動時自動更新：程式一啟動就先問 GitHub 最新版本，版本不同就下載更新，再用新版重新啟動。

- 只換程式檔案，不碰 data/（資料庫、備份）、config.json（同步設定）、.venv/（套件）
- 舊版程式先搬到 versions/舊版本號_時間/，保留最近 3 份
- 任何一步失敗就換回舊版，照常啟動；新版啟動失敗也會自動換回舊版（見 run.py）
- 沒有網路、GitHub 連不上：跳過，不影響使用
- 用 git clone 下載的（有 .git 資料夾）：跳過，請用 git pull 更新
- 不想自動更新：config.json 加上 "auto_update": false

這個檔案只用 Python 標準函式庫，而且在載入其他程式之前執行。
"""
from __future__ import annotations

import base64
import datetime as _dt
import io
import json
import os
import re
import shutil
import ssl
import subprocess
import sys
import tempfile
import time
import urllib.request
import zipfile

APP_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEFAULT_REPO = "iloveinpeace/TWSmallCompany-FinanceErp"
PROTECTED = {"data", "config.json", ".venv", "versions", ".git", ".DS_Store", "__pycache__"}
KEEP_VERSIONS = 3
TIMEOUT = 6


def log(msg: str) -> None:
    print(f"[自動更新] {msg}", flush=True)


def local_version(app_dir: str = APP_DIR) -> str:
    with open(os.path.join(app_dir, "erp", "__init__.py"), encoding="utf-8") as f:
        m = re.search(r'__version__\s*=\s*"([^"]+)"', f.read())
    return m.group(1) if m else "0.0.0"


def parse(v: str) -> tuple:
    nums = re.findall(r"\d+", v or "")
    return tuple(int(x) for x in nums[:3]) + (0,) * (3 - len(nums[:3]))


def _config(app_dir: str) -> dict:
    p = os.environ.get("ERP_CONFIG", os.path.join(app_dir, "config.json"))
    try:
        with open(p, encoding="utf-8") as f:
            return json.load(f)
    except Exception:  # noqa
        return {}


def _repo(app_dir: str) -> str:
    return os.environ.get("ERP_UPDATE_REPO") or _config(app_dir).get("update_repo") or DEFAULT_REPO


def _get(url: str, binary: bool = False):
    """下載網址。Python 的憑證設定有問題時（macOS 常見），改用系統的 curl。"""
    req = urllib.request.Request(url, headers={"User-Agent": "TWSmallCompany-FinanceErp-updater",
                                               "Accept": "application/vnd.github+json"})
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT if not binary else 60) as r:
            data = r.read()
    except (ssl.SSLError, urllib.error.URLError) as e:
        if not isinstance(getattr(e, "reason", e), ssl.SSLError) and not isinstance(e, ssl.SSLError):
            raise
        out = subprocess.run(["curl", "-fsSL", "--max-time", "60" if binary else str(TIMEOUT),
                              "-H", "User-Agent: TWSmallCompany-FinanceErp-updater", url],
                             capture_output=True, check=True)
        data = out.stdout
    return data if binary else json.loads(data.decode("utf-8"))


def latest_release(repo: str) -> dict | None:
    """GitHub 上最新的正式版本：{version, zip_url, notes}。"""
    try:
        api = os.environ.get("ERP_UPDATE_API", "https://api.github.com")   # 測試用
        r = _get(f"{api}/repos/{repo}/releases/latest")
    except urllib.error.HTTPError as e:
        if e.code == 404:      # 沒有 Release 時，改看 main 分支上的版本號
            return main_branch(repo, api)
        raise
    return {"version": r.get("tag_name", "").lstrip("vV"), "zip_url": r.get("zipball_url"),
            "notes": (r.get("body") or "").strip(), "name": r.get("name") or r.get("tag_name")}


def main_branch(repo: str, api: str, branch: str = "main") -> dict | None:
    """沒有 Release 時的備案：讀 main 分支的 erp/__init__.py 版本號，下載 main 的壓縮檔。
    維護者只要把改好的程式（含新版本號）推到 main，大家下次開啟就會更新。"""
    try:
        r = _get(f"{api}/repos/{repo}/contents/erp/__init__.py?ref={branch}")
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return None
        raise
    text = base64.b64decode(r.get("content", "")).decode("utf-8", "replace")
    m = re.search(r"__version__\s*=\s*['\"]([^'\"]+)['\"]", text)
    if not m:
        return None
    return {"version": m.group(1), "zip_url": f"{api}/repos/{repo}/zipball/{branch}", "notes": "",
            "name": m.group(1)}


def changelog_notes(root: str, version: str) -> str:
    """從 CHANGELOG.md 取出某一版的說明。"""
    try:
        text = open(os.path.join(root, "CHANGELOG.md"), encoding="utf-8").read()
    except OSError:
        return ""
    out, on = [], False
    for line in text.splitlines():
        if line.startswith("## "):
            if on:
                break
            on = re.search(rf"\b{re.escape(version)}\b", line) is not None
            continue
        if on:
            out.append(line)
    return "\n".join(out).strip()


def _extract(data: bytes, dest: str) -> str:
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        for n in z.namelist():           # 擋掉 ../ 之類的路徑
            p = os.path.normpath(n)
            if p.startswith("..") or os.path.isabs(p):
                raise ValueError(f"更新檔內容有問題：{n}")
        z.extractall(dest)
    tops = [d for d in os.listdir(dest) if os.path.isdir(os.path.join(dest, d))]
    if len(tops) != 1:
        raise ValueError("更新檔格式不對")
    return os.path.join(dest, tops[0])


def _prune(versions_dir: str) -> None:
    olds = sorted(d for d in os.listdir(versions_dir) if os.path.isdir(os.path.join(versions_dir, d)))
    for d in olds[:-KEEP_VERSIONS]:
        shutil.rmtree(os.path.join(versions_dir, d), ignore_errors=True)


def install(new_root: str, app_dir: str, old_version: str) -> str:
    """把 new_root 的程式換進 app_dir。回傳舊版的備份資料夾。失敗時自動換回舊版再丟出錯誤。"""
    backup = os.path.join(app_dir, "versions", f"{old_version}_{_dt.datetime.now():%Y%m%d_%H%M%S}")
    os.makedirs(backup)
    moved: list[str] = []
    try:
        for name in sorted(os.listdir(new_root)):
            if name in PROTECTED:
                continue
            dst = os.path.join(app_dir, name)
            if os.path.lexists(dst):
                shutil.move(dst, os.path.join(backup, name))
            moved.append(name)
            src = os.path.join(new_root, name)
            if os.path.isdir(src):
                shutil.copytree(src, dst)
            else:
                shutil.copy2(src, dst)
        for name in os.listdir(app_dir):
            if name.endswith(".command"):
                os.chmod(os.path.join(app_dir, name), 0o755)
        with open(os.path.join(backup, ".installed"), "w", encoding="utf-8") as f:
            json.dump(moved, f)
    except Exception:
        rollback(app_dir, backup, moved)
        raise
    _prune(os.path.join(app_dir, "versions"))
    return backup


def rollback(app_dir: str, backup: str, moved: list[str] | None = None) -> None:
    """換回 backup 裡的舊版程式。"""
    if moved is None:
        try:
            with open(os.path.join(backup, ".installed"), encoding="utf-8") as f:
                moved = json.load(f)
        except Exception:  # noqa
            moved = [n for n in os.listdir(backup) if not n.startswith(".")]
    for name in moved:
        dst = os.path.join(app_dir, name)
        if os.path.isdir(dst) and not os.path.islink(dst):
            shutil.rmtree(dst, ignore_errors=True)
        elif os.path.lexists(dst):
            os.remove(dst)
        old = os.path.join(backup, name)
        if os.path.lexists(old):
            shutil.move(old, dst)
    shutil.rmtree(backup, ignore_errors=True)


def _requirements_changed(old_backup: str, app_dir: str) -> bool:
    def read(p):
        try:
            with open(p, encoding="utf-8") as f:
                return f.read().strip()
        except OSError:
            return ""
    return read(os.path.join(old_backup, "requirements.txt")) != read(os.path.join(app_dir, "requirements.txt"))


def check_and_update(app_dir: str = APP_DIR) -> dict:
    """回傳 {"action": skip/latest/updated/failed, "message": ..., ...}。updated 時呼叫端要重新啟動程式。"""
    if os.environ.get("ERP_NO_UPDATE") or _config(app_dir).get("auto_update") is False:
        return {"action": "skip", "message": "自動更新已關閉"}
    if os.path.isdir(os.path.join(app_dir, ".git")):
        return {"action": "skip", "message": "這是 git 下載的版本，請用 git pull 更新"}
    cur = local_version(app_dir)
    try:
        rel = latest_release(_repo(app_dir))
    except Exception as e:  # noqa
        return {"action": "skip", "message": f"無法檢查新版本（{e.__class__.__name__}），先用目前的 {cur} 版"}
    if not rel or not rel["version"] or not rel["zip_url"]:
        return {"action": "latest", "message": f"目前是 {cur} 版"}
    if parse(rel["version"]) <= parse(cur):
        return {"action": "latest", "message": f"已是最新版 {cur}"}
    if rel["version"] in _bad_versions():
        return {"action": "skip", "message": f"{rel['version']} 版之前在這台電腦啟動失敗，先用 {cur} 版"}
    log(f"發現新版本 {rel['version']}（目前 {cur}），下載中…")
    tmp = tempfile.mkdtemp(prefix="erp-update-")
    try:
        root = _extract(_get(rel["zip_url"], binary=True), tmp)
        if not os.path.isfile(os.path.join(root, "run.py")) or local_version(root) != rel["version"]:
            raise ValueError("下載的檔案跟版本號對不上")
        if not rel["notes"]:
            rel["notes"] = changelog_notes(root, rel["version"])
        backup = install(root, app_dir, cur)
        if _requirements_changed(backup, app_dir):
            log("安裝新版需要的套件…")
            r = subprocess.run([sys.executable, "-m", "pip", "install", "-q", "-r",
                                os.path.join(app_dir, "requirements.txt")])
            if r.returncode != 0:
                rollback(app_dir, backup)
                raise ValueError("新版需要的套件安裝失敗（請確認網路）")
        log(f"已更新到 {rel['version']}")
        return {"action": "updated", "from": cur, "to": rel["version"], "backup": backup, "notes": rel["notes"],
                "message": f"已自動更新：{cur} → {rel['version']}"}
    except Exception as e:  # noqa
        log(f"更新失敗，繼續使用 {cur} 版：{e}")
        return {"action": "failed", "message": f"自動更新到 {rel['version']} 失敗，先用 {cur} 版：{e}"}
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def restart() -> None:
    """用同一個 Python 重新執行 run.py（載入新版程式）。"""
    args = [sys.executable] + sys.argv
    if os.name == "nt":      # Windows 的 execv 會讓啟動視窗提早結束，改成等子程序
        sys.exit(subprocess.call(args))
    os.execv(sys.executable, args)


BAD_FILE = os.path.join(APP_DIR, "versions", ".bad_versions")


def _bad_versions() -> set:
    try:
        with open(BAD_FILE, encoding="utf-8") as f:
            return set(json.load(f))
    except Exception:  # noqa
        return set()


def mark_bad(version: str) -> None:
    os.makedirs(os.path.dirname(BAD_FILE), exist_ok=True)
    with open(BAD_FILE, "w", encoding="utf-8") as f:
        json.dump(sorted(_bad_versions() | {version}), f)


def main_guard() -> str:
    """run.py 一開始呼叫。有新版就更新並重新啟動（這個函式不會回來）。

    回傳值：剛更新完、正在用新版啟動時，回傳舊版的備份資料夾（新版啟動失敗時用來換回）；其他情況回傳空字串。
    """
    just = os.environ.pop("ERP_JUST_UPDATED", "")
    if just:
        return just
    res = check_and_update()
    if res["action"] == "failed":
        os.environ["ERP_UPDATE_MSG"] = res["message"]
    if res["action"] != "updated":
        log(res["message"])
        return ""
    os.environ["ERP_JUST_UPDATED"] = res["backup"]
    os.environ["ERP_UPDATE_MSG"] = res["message"]
    os.environ["ERP_UPDATE_NOTES"] = (res.get("notes") or "")[:4000]
    time.sleep(0.2)
    restart()
    return ""


def undo_failed_update(backup: str, error: Exception) -> None:
    """新版啟動失敗：換回舊版、記下這個版本不要再自動裝，然後用舊版重新啟動。"""
    bad = local_version()
    log(f"新版 {bad} 啟動失敗（{error}），換回舊版…")
    rollback(APP_DIR, backup)
    mark_bad(bad)
    os.environ["ERP_NO_UPDATE"] = "1"
    os.environ["ERP_UPDATE_MSG"] = f"新版 {bad} 啟動失敗，已自動換回舊版，之後不會再自動安裝 {bad}。"
    restart()
