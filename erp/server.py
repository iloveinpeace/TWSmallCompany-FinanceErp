"""本地網頁伺服器（只用 Python 標準函式庫）。"""
from __future__ import annotations

import base64
import datetime as _dt
import json
import os
import shutil
import sqlite3
import threading
import time
import traceback
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, quote, urlparse

from . import __version__, auth, bank_import, coa, db, excel_export, report_import, reports, sync, templates

STATIC = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static")
LOCK = threading.RLock()
CONN = None
WORKER = None
SYNCER = None
STARTUP_MSG = []
XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
COOKIE = "erp_session"
ALLOWED_HOSTS: set[str] = set()   # run() 設定；空集合＝不檢查（綁在非本機位址時）

# 權限：不在這裡的 API，唯讀只能 GET，記帳和管理員都可以寫
ADMIN_ONLY = {("users", None), ("settings", "PUT"), ("accounts/import", None), ("sync/config", None),
              ("sync/force", None)}
# 唯讀帳號、唯讀電腦也可以呼叫的 POST（不會修改公司資料）
NOT_A_WRITE = {"sync/now", "app/quit"}


def _q(qs, k, default=None):
    v = qs.get(k, [default])[0]
    return v or default


class Handler(BaseHTTPRequestHandler):
    server_version = "SimpleERP"

    def log_message(self, fmt, *args):  # 安靜一點
        pass

    # ------------------------------------------------ helpers
    def _send(self, code, body: bytes, ctype="application/json; charset=utf-8", extra=None):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def _json(self, obj, code=200):
        self._send(code, json.dumps(obj, ensure_ascii=False, default=str).encode("utf-8"))

    def _body(self):
        n = int(self.headers.get("Content-Length") or 0)
        return json.loads(self.rfile.read(n) or b"{}") if n else {}

    def _static(self, path):
        if path in ("", "/"):
            path = "/index.html"
        full = os.path.normpath(os.path.join(STATIC, path.lstrip("/")))
        if not full.startswith(STATIC) or not os.path.isfile(full):
            return self._send(404, b"not found", "text/plain")
        ctype = {".html": "text/html", ".js": "application/javascript", ".css": "text/css"}.get(
            os.path.splitext(full)[1], "application/octet-stream")
        with open(full, "rb") as f:
            self._send(200, f.read(), ctype + "; charset=utf-8")

    def _cookie_token(self):
        c = SimpleCookie(self.headers.get("Cookie") or "")
        return c[COOKIE].value if COOKIE in c else None

    def _set_cookie(self, token: str | None):
        if token:
            return {"Set-Cookie": f"{COOKIE}={token}; Path=/; HttpOnly; SameSite=Strict"}
        return {"Set-Cookie": f"{COOKIE}=; Path=/; HttpOnly; SameSite=Strict; Max-Age=0"}

    def _host_ok(self) -> bool:
        """擋掉 DNS rebinding 和其他網站從瀏覽器偷打本機 API。"""
        if ALLOWED_HOSTS and (self.headers.get("Host") or "") not in ALLOWED_HOSTS:
            return False
        origin = self.headers.get("Origin")
        if origin and ALLOWED_HOSTS and urlparse(origin).netloc not in ALLOWED_HOSTS:
            return False
        return True

    def _dispatch(self, method):
        u = urlparse(self.path)
        if not self._host_ok():
            return self._send(403, b"forbidden", "text/plain")
        if not u.path.startswith("/api/"):
            if method == "GET":
                return self._static(u.path)
            return self._send(404, b"", "text/plain")
        qs = parse_qs(u.query)
        parts = u.path[5:].strip("/").split("/")
        try:
            r = parts[0]
            with LOCK:
                state = db.setup_state(CONN)
            if r in ("auth", "setup", "version"):
                with LOCK:
                    return self._public_api(method, parts, state)
            if state != "ready":
                return self._json({"error": "請先完成公司設定", "setup": state}, 409)
            with LOCK:
                uid = auth.SESSIONS.get(self._cookie_token())
                user = auth.get_user(CONN, uid) if uid else None
            if not user or not user["active"]:
                return self._json({"error": "請先登入", "login": True}, 401)
            key = "/".join(parts[:2])
            write = method != "GET" and key not in NOT_A_WRITE
            if (r, None) in ADMIN_ONLY or (key, None) in ADMIN_ONLY or (r, method) in ADMIN_ONLY:
                if user["role"] != "admin":
                    return self._json({"error": "只有管理員可以做這件事"}, 403)
            if write and user["role"] == "viewer":
                return self._json({"error": "你的帳號是「唯讀」，只能查看資料。"}, 403)
            if write and r != "sync" and sync.load_config().get("role") == "viewer":
                return self._json({"error": "這台電腦是「檢視端」，只能查看資料，不能修改。"}, 403)
            self.user = user
            with LOCK:
                if write and r != "sync" and SYNCER:
                    SYNCER.mark_dirty()     # 回應送出前就標記，避免前端馬上按同步時漏掉這筆修改
                return self._api(method, parts, qs)
        except ValueError as e:
            self._json({"error": str(e)}, 400)
        except Exception as e:  # noqa
            traceback.print_exc()
            self._json({"error": f"系統錯誤：{e}"}, 500)

    # ------------------------------------------------ 不用登入的 API：狀態、登入、第一次啟動精靈
    def _public_api(self, m, p, state):
        c = CONN
        r = p[0]
        sub = p[1] if len(p) > 1 else ""
        if r == "version":
            return self._json({"version": __version__, **UPDATE_INFO})
        if r == "auth":
            if sub == "status":
                uid = auth.SESSIONS.get(self._cookie_token())
                user = auth.get_user(c, uid) if uid and state == "ready" else None
                st = db.get_settings(c)
                return self._json({
                    "state": state, "version": __version__,
                    "user": user if user and user["active"] else None,
                    "company_name": st.get("company_name", ""), "tax_id": st.get("tax_id", ""),
                    "device_readonly": sync.load_config().get("role") == "viewer",
                    "update": UPDATE_INFO,
                })
            if sub == "login" and m == "POST":
                b = self._body()
                user = auth.login(c, b.get("username", ""), b.get("password", ""))
                token = auth.SESSIONS.create(user["id"])
                return self._send(200, json.dumps({"user": user}, ensure_ascii=False).encode(),
                                  extra=self._set_cookie(token))
            if sub == "logout" and m == "POST":
                auth.SESSIONS.drop(self._cookie_token())
                return self._send(200, b'{"ok":true}', extra=self._set_cookie(None))
            if sub == "password" and m == "POST":
                uid = auth.SESSIONS.get(self._cookie_token())
                if not uid:
                    return self._json({"error": "請先登入", "login": True}, 401)
                b = self._body()
                auth.change_own_password(c, uid, b.get("old", ""), b.get("new", ""))
                if SYNCER:
                    SYNCER.mark_dirty()
                return self._json({"ok": True})
        if r == "setup":
            if sub == "status":
                return self._json({"state": state, "charts": coa.CHARTS, "candidates": sync.candidate_dirs(),
                                   "settings": db.get_settings(c) if state == "upgrade" else {},
                                   "counts": _counts(c)})
            if state == "ready":
                return self._json({"error": "公司已經設定好了，請直接登入"}, 409)
            if m != "POST":
                return self._json({"error": "not found"}, 404)
            b = self._body()
            if sub == "create" and state == "new":
                return self._json(_setup_company(c, b, new=True))
            if sub == "upgrade" and state == "upgrade":
                return self._json(_setup_company(c, b, new=False))
            if sub == "restore":
                _restore(b)
                return self._json({"state": db.setup_state(CONN), "counts": _counts(CONN)})
            if sub == "join":
                _join(b)
                return self._json({"state": db.setup_state(CONN), "counts": _counts(CONN)})
        return self._json({"error": "not found"}, 404)

    def do_GET(self):
        self._dispatch("GET")

    def do_POST(self):
        self._dispatch("POST")

    def do_PUT(self):
        self._dispatch("PUT")

    def do_DELETE(self):
        self._dispatch("DELETE")

    # ------------------------------------------------ API
    def _file(self, data: bytes, name: str):
        return self._send(200, data, XLSX, {"Content-Disposition": f"attachment; filename*=UTF-8''{quote(name)}"})

    def _api(self, m, p, qs):
        c = CONN
        start, end = _q(qs, "start"), _q(qs, "end")
        r = p[0]
        if r == "settings":
            if m == "PUT":
                b = self._body()
                if "tax_id" in b:
                    b["tax_id"] = auth.check_tax_id(b["tax_id"])
                if "company_name" in b and not str(b["company_name"]).strip():
                    raise ValueError("請輸入公司名稱")
                db.set_settings(c, b)
            return self._json(db.get_settings(c))
        if r == "users":
            if m == "GET":
                return self._json({"users": auth.list_users(c), "roles": auth.ROLES})
            if m == "POST" and len(p) == 1:
                b = self._body()
                auth.create_user(c, b.get("username", ""), b.get("password", ""), b.get("role", "viewer"),
                                 b.get("display_name", ""))
                return self._json({"users": auth.list_users(c), "roles": auth.ROLES})
            if m == "PUT" and len(p) == 2:
                auth.update_user(c, int(p[1]), self._body())
                return self._json({"users": auth.list_users(c), "roles": auth.ROLES})
        if r == "accounts":
            if len(p) > 1 and p[1] == "usage":
                return self._json(db.account_usage(c))
            if len(p) > 1 and p[1] == "import" and m == "POST":
                b = self._body()
                rows = coa.read_chart_rows(b["filename"], base64.b64decode(b["content"]))
                coa.backup_db(db.DB_PATH, "before_chart_import")
                res = coa.apply_chart(c, rows, deactivate_missing=bool(b.get("deactivate_missing")))
                db.fix_default_settings(c)
                return self._json(res)
            if m == "POST":
                db.save_account(c, self._body())
            return self._json(db.accounts(c, include_inactive=True))
        if r == "open-items":
            accts = [a for a in (_q(qs, "accounts", "") or "").split(",") if a]
            eid = _q(qs, "entry_id")
            return self._json(db.open_items(c, accts, int(eid) if eid else None))
        if r == "entries":
            if m == "GET" and len(p) == 1:
                return self._json(db.list_entries(c, start, end, _q(qs, "q", "")))
            if m == "POST":
                return self._json({"id": db.save_entry(c, self._body(), user=self.user["username"])})
            if m == "PUT" and len(p) == 2:
                return self._json({"id": db.save_entry(c, self._body(), int(p[1]), user=self.user["username"])})
            if m == "DELETE" and len(p) == 2:
                db.delete_entry(c, int(p[1]))
                return self._json({"ok": True})
        if r == "reports":
            kind = p[1] if len(p) > 1 else "overview"
            fn = {
                "overview": lambda: reports.overview(c, start, end),
                "balance": lambda: reports.balance_sheet(c, end),
                "income": lambda: reports.income_statement(c, start, end),
                "cashflow": lambda: reports.cash_flow(c, start, end),
                "equity": lambda: reports.equity_statement(c, start, end),
                "trial": lambda: reports.trial_balance(c, start, end, _q(qs, "level", "detail"), _q(qs, "zero") == "1"),
                "ledger": lambda: reports.ledger(c, _q(qs, "code", ""), start, end),
            }.get(kind)
            if fn:
                return self._json(fn())
        if r == "bank":
            sub = p[1] if len(p) > 1 else "list"
            if sub == "list":
                return self._json(bank_import.list_bank_tx(c, _q(qs, "status", "pending")))
            if sub == "import" and m == "POST":
                b = self._body()
                data = base64.b64decode(b["content"])
                return self._json(bank_import.import_file(c, b["filename"], data, b.get("bank_account") or db.get_settings(c).get("default_bank_account", "1103-01")))
            if sub == "preview" and m == "POST":
                b = self._body()
                return self._json(bank_import.parse_file(b["filename"], base64.b64decode(b["content"]))[:20])
            if sub == "book" and m == "POST":
                return self._json({"created": bank_import.create_entries(c, self._body()["items"])})
            if sub == "ignore" and m == "POST":
                b = self._body()
                c.executemany("UPDATE bank_tx SET ignored=? WHERE id=?", [(int(b.get("ignored", 1)), i) for i in b["ids"]])
                c.commit()
                return self._json({"ok": True})
            if sub == "delete" and m == "POST":
                c.executemany("DELETE FROM bank_tx WHERE id=? AND entry_id IS NULL", [(i,) for i in self._body()["ids"]])
                c.commit()
                return self._json({"ok": True})
        if r == "import-report" and m == "POST":
            b = self._body()
            return self._json(report_import.import_report(c, b["filename"], base64.b64decode(b["content"])))
        if r == "template":
            return self._file(templates.report_import_template(c), "款項明細匯入範本.xlsx")
        if r == "export" and len(p) > 1 and p[1] == "trial":
            data = excel_export.trial_balance_xlsx(c, start, end, _q(qs, "level", "detail"))
            return self._file(data, f"{db.get_settings(c).get('company_name','公司')}_科目餘額表_{_dt.date.today():%Y%m%d}.xlsx")
        if r == "app" and len(p) > 1 and p[1] == "quit" and m == "POST":
            threading.Thread(target=_quit, daemon=True).start()
            return self._json({"ok": True})
        if r == "sync":
            sub = p[1] if len(p) > 1 else "status"
            SYNCER.user = self.user["username"]
            if sub == "config" and m == "POST":
                b = self._body()
                cfg = sync.load_config()
                role = b.get("role", "off")
                if role not in ("off", "editor", "viewer"):
                    raise ValueError("角色只能是 off／editor／viewer")
                d = os.path.expanduser((b.get("cloud_dir") or "").strip())
                if role != "off" and not os.path.isdir(d):
                    raise ValueError(f"找不到這個資料夾：{d}")
                changed_dir = d != cfg.get("cloud_dir")
                if cfg.get("role") != "off" and role == "off":
                    sync.heartbeat(cfg, leaving=True)
                cfg.update(role=role, cloud_dir=d, last_error="", conflicts=[],
                           device_name=(b.get("device_name") or cfg.get("device_name") or "").strip()[:40])
                if changed_dir:
                    # 換了資料夾：以前的同步紀錄不算數；可以記帳的電腦把本機資料當成新修改，跟雲端合併
                    cfg.update(last_rev=0, last_sync_version="", dirty=role == "editor")
                    try:
                        os.remove(sync.base_path(db.DB_PATH))
                    except OSError:
                        pass
                sync.save_config(cfg)
                if role != "off":
                    return self._json(SYNCER.sync())
            elif sub == "now" and m == "POST":
                return self._json(SYNCER.sync(choices=self._body().get("choices")))
            elif sub == "force" and m == "POST":
                mode = self._body().get("mode")
                if mode not in ("push", "pull"):
                    raise ValueError("mode 只能是 push 或 pull")
                if mode == "push" and sync.load_config().get("role") != "editor":
                    raise ValueError("只有可以記帳的電腦能上傳")
                return self._json(SYNCER.sync(mode=mode))
            st = SYNCER.status()
            st["startup_message"] = " ".join(STARTUP_MSG)
            return self._json(st)
        if r == "export":
            data = excel_export.build(c, start, end)
            name = f"{db.get_settings(c).get('company_name','公司')}_財務報告_{_dt.date.today():%Y%m%d}.xlsx"
            return self._file(data, name)
        return self._json({"error": "not found"}, 404)


def _counts(c) -> dict:
    return {k: c.execute(f"SELECT COUNT(*) FROM {k}").fetchone()[0] for k in ("accounts", "entries", "users")}


def _setup_company(c, b: dict, new: bool) -> dict:
    """建立新公司（new=True）或把舊版資料升級成有帳號的版本。"""
    name = (b.get("company_name") or "").strip()
    if not name:
        raise ValueError("請輸入公司名稱")
    tax_id = auth.check_tax_id(b.get("tax_id", ""))
    username = auth.check_username(b.get("username", ""))
    auth.check_password_rule(b.get("password", ""))
    if b.get("password") != b.get("password2", b.get("password")):
        raise ValueError("兩次輸入的密碼不一樣")
    month = str(b.get("fiscal_start_month") or "1")
    if not month.isdigit() or not 1 <= int(month) <= 12:
        raise ValueError("會計年度起始月份要是 1～12")
    if new:
        chart = b.get("chart") or "basic"
        if chart == "file":
            f = b.get("chart_file") or {}
            if not f.get("content"):
                raise ValueError("請選擇科目表檔案")
            rows = coa.read_chart_rows(f.get("filename", "chart.csv"), base64.b64decode(f["content"]))
        else:
            rows = coa.builtin_chart(chart)
        coa.apply_chart(c, rows)
        db.fix_default_settings(c)
    db.set_settings(c, {"company_name": name, "tax_id": tax_id, "owner_name": (b.get("owner_name") or "").strip(),
                        "fiscal_start_month": month})
    auth.create_user(c, username, b["password"], "admin", b.get("display_name") or username)
    return {"state": db.setup_state(c), "counts": _counts(c)}


def _restore(b: dict) -> None:
    """從 .db 備份檔還原（只在還沒設定公司時開放）。先檢查檔案，再取代。"""
    data = base64.b64decode(b.get("content") or "")
    if not data.startswith(b"SQLite format 3"):
        raise ValueError("這不是本系統的資料庫備份檔（.db）")
    tmp = db.DB_PATH + ".restore"
    with open(tmp, "wb") as f:
        f.write(data)
    try:
        t = sqlite3.connect(tmp)
        try:
            if t.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                raise ValueError("備份檔損毀，無法還原")
            names = {r[0] for r in t.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            if not {"accounts", "entries", "lines"} <= names:
                raise ValueError("這個檔案不是本系統的資料庫")
        finally:
            t.close()
    except sqlite3.DatabaseError as e:
        os.remove(tmp)
        raise ValueError(f"無法讀取備份檔：{e}")
    except ValueError:
        os.remove(tmp)
        raise
    _reopen(lambda: (coa.backup_db(db.DB_PATH, "before_restore"), os.replace(tmp, db.DB_PATH)))


def _join(b: dict) -> None:
    """加入既有公司：指定雲端資料夾，下載裡面的資料庫。"""
    d = os.path.expanduser((b.get("cloud_dir") or "").strip())
    role = b.get("role") or "editor"
    if role not in ("editor", "viewer"):
        raise ValueError("角色只能是編輯端或檢視端")
    if not d or not os.path.isdir(d):
        raise ValueError(f"找不到這個資料夾：{d}")
    cfg = sync.load_config()
    cfg.update(role=role, cloud_dir=d, last_error="", last_rev=0, last_sync_version="", dirty=False, conflicts=[])
    if not sync.cloud_meta(cfg):
        raise ValueError("這個資料夾裡沒有公司資料（找不到 erp.db 和 erp-sync.json），請確認選的是第一台電腦設定的那個資料夾")
    sync.save_config(cfg)
    st = SYNCER.sync(mode="pull")
    if st["state"] == "error":
        raise ValueError(st["message"])


def _open():
    global CONN
    CONN = db.connect()
    msg = db.init_db(CONN)
    if msg:
        STARTUP_MSG.append(msg)
        print(msg)


def _reopen(action):
    """關閉資料庫 → 執行 action（例如用雲端檔案覆蓋）→ 重新打開。"""
    global CONN
    with LOCK:
        if CONN is not None:
            CONN.close()
        try:
            action()
        finally:
            _open()


def _quit():
    """「關閉 ERP」按鈕：先把還沒上傳的修改同步出去，再結束程式。"""
    time.sleep(0.3)
    try:
        WORKER.flush()
    finally:
        print("已關閉。")
        os._exit(0)


UPDATE_INFO = {"message": "", "notes": ""}


def prepare():
    """打開資料庫（含結構升級）。剛自動更新完時，這一步失敗會換回舊版（見 run.py）。"""
    if os.environ.get("ERP_UPDATE_MSG"):
        UPDATE_INFO.update(message=os.environ.pop("ERP_UPDATE_MSG"), notes=os.environ.pop("ERP_UPDATE_NOTES", ""))
        STARTUP_MSG.append(UPDATE_INFO["message"])
    if CONN is None:
        _open()


def run(host="127.0.0.1", port=8765, open_browser=True):
    global WORKER, SYNCER
    if host in ("127.0.0.1", "localhost"):
        ALLOWED_HOSTS.update({f"127.0.0.1:{port}", f"localhost:{port}"})
    prepare()
    SYNCER = sync.Syncer(lambda: CONN, _reopen, LOCK, db.DB_PATH)
    if sync.load_config().get("role") != "off":
        st = SYNCER.sync()          # 啟動時先同步一次
        if st.get("message"):
            STARTUP_MSG.append(st["message"])
            print("雲端同步：" + st["message"])
    WORKER = sync.Worker(SYNCER)
    import signal

    def _bye(*_):
        WORKER.flush()
        os._exit(0)
    for sig in (signal.SIGTERM, getattr(signal, "SIGHUP", None)):
        if sig:
            signal.signal(sig, _bye)
    srv = ThreadingHTTPServer((host, port), Handler)
    url = f"http://{host}:{port}/"
    print(f"台灣小公司財務 ERP {__version__} 已啟動：{url}")
    print(f"資料庫位置：{db.DB_PATH}")
    print("要結束請在網頁右上角按「關閉 ERP」，或在這個視窗按 Ctrl+C（都會先把修改上傳到雲端）。")
    if open_browser:
        import webbrowser
        threading.Timer(0.8, lambda: webbrowser.open(url)).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\n正在結束…")
        WORKER.flush()
        print("已結束。")
