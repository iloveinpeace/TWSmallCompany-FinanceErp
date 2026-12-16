"""基本測試：空白資料庫、建立公司、權限、統一編號、舊資料升級。執行：python3 -m unittest discover -s tests"""
import json
import os
import sqlite3
import sys
import tempfile
import threading
import unittest
import urllib.request
from http.server import ThreadingHTTPServer

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from erp import auth, coa, db  # noqa: E402


class TaxIdTest(unittest.TestCase):
    def test_valid(self):
        for t in ("22099131", "04595257", "10458575"):
            self.assertEqual(auth.check_tax_id(t), t)

    def test_invalid(self):
        for t in ("12345678", "1234567", "abcdefgh"):
            with self.assertRaises(ValueError):
                auth.check_tax_id(t)

    def test_blank_allowed(self):
        self.assertEqual(auth.check_tax_id(""), "")


class PasswordTest(unittest.TestCase):
    def test_hash_and_verify(self):
        h = auth.hash_password("abcd1234")
        self.assertNotIn("abcd1234", h)
        self.assertTrue(auth.verify_password("abcd1234", h))
        self.assertFalse(auth.verify_password("abcd1235", h))

    def test_rules(self):
        with self.assertRaises(ValueError):
            auth.check_password_rule("short")
        with self.assertRaises(ValueError):
            auth.check_username("a b")


class ChartTest(unittest.TestCase):
    def test_builtin_charts_cover_defaults(self):
        for kind in coa.CHARTS:
            codes = {c for c, _ in coa.builtin_chart(kind)}
            for k in db.ACCT_SETTING_KEYS:
                self.assertIn(db.DEFAULT_SETTINGS[k], codes, f"{kind} 缺少預設科目 {k}")
            for code in coa.KEYWORDS:
                if kind == "full":
                    self.assertIn(code, codes, f"關鍵字科目 {code} 不在完整版")


class DbTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.path = os.path.join(self.tmp, "erp.db")
        self.conn = db.connect(self.path)
        db.init_db(self.conn, self.path)

    def test_new_db_is_blank(self):
        self.assertEqual(db.setup_state(self.conn), "new")
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM accounts").fetchone()[0], 0)
        self.assertEqual(db.get_settings(self.conn)["company_name"], "")

    def test_entry_gets_uid_and_user(self):
        coa.apply_chart(self.conn, coa.builtin_chart("basic"))
        auth.create_user(self.conn, "admin", "abcd1234", "admin")
        eid = db.save_entry(self.conn, {"date": "2026-01-01", "lines": [
            {"account_code": "6289", "debit": 100}, {"account_code": "1101", "credit": 100}]}, user="admin")
        r = self.conn.execute("SELECT uid, created_by FROM entries WHERE id=?", (eid,)).fetchone()
        self.assertEqual(len(r["uid"]), 32)
        self.assertEqual(r["created_by"], "admin")

    def test_last_admin_protected(self):
        uid = auth.create_user(self.conn, "admin", "abcd1234", "admin")
        with self.assertRaises(ValueError):
            auth.update_user(self.conn, uid, {"role": "viewer"})

    def test_upgrade_old_database(self):
        old = os.path.join(self.tmp, "old.db")
        c = sqlite3.connect(old)
        c.executescript(db.SCHEMA)
        c.execute("DROP TABLE users")
        c.execute("INSERT INTO accounts(code,name,type) VALUES ('1101','現金','asset'),('6289','雜費','expense')")
        c.execute("INSERT INTO entries(date,description) VALUES ('2026-01-01','舊資料')")
        c.commit()
        c.close()
        conn = db.connect(old)
        db.init_db(conn, old)
        self.assertEqual(db.setup_state(conn), "upgrade")
        self.assertEqual(conn.execute("PRAGMA user_version").fetchone()[0], db.SCHEMA_VERSION)
        self.assertTrue(conn.execute("SELECT uid FROM entries").fetchone()[0])
        self.assertTrue(os.listdir(os.path.join(self.tmp, "backups")))

    def test_status_moved_out_of_category(self):
        """分類欄填「未付款」：存檔時搬到狀態欄；舊資料升級時也一樣。"""
        coa.apply_chart(self.conn, coa.builtin_chart("basic"))
        L = [{"account_code": "6289", "debit": 100}, {"account_code": "2171", "credit": 100}]
        eid = db.save_entry(self.conn, {"date": "2026-01-01", "category": "未付款", "lines": L})
        r = self.conn.execute("SELECT category, status FROM entries WHERE id=?", (eid,)).fetchone()
        self.assertEqual((r["category"], r["status"]), ("一般支出", "未付款"))
        eid = db.save_entry(self.conn, {"date": "2026-01-01", "category": "薪資", "status": "未付款", "lines": L})
        r = self.conn.execute("SELECT category, status FROM entries WHERE id=?", (eid,)).fetchone()
        self.assertEqual((r["category"], r["status"]), ("薪資", "未付款"))
        # 模擬舊版資料
        self.conn.execute("UPDATE entries SET category='未付款', status='未付款／支付命令' WHERE id=?", (eid,))
        self.conn.execute("UPDATE settings SET value='一般支出,未付款,收入' WHERE key='categories'")
        self.conn.execute("PRAGMA user_version = 2")
        db.init_db(self.conn, self.path)
        r = self.conn.execute("SELECT category, status FROM entries WHERE id=?", (eid,)).fetchone()
        self.assertEqual((r["category"], r["status"]), ("一般支出", "未付款／支付命令"))
        self.assertEqual(db.get_settings(self.conn)["categories"], "一般支出,收入")
        self.assertFalse(db.is_status_word("代墊款"))
        self.assertTrue(db.is_status_word("已代墊／返還待確認"))

    def test_advances_by_person(self):
        """代墊款依代墊人彙總；代墊付薪資這種沒有費用的分錄也算進去，但不重複算支出。"""
        from erp import reports
        coa.apply_chart(self.conn, coa.builtin_chart("basic"))
        adv = db.get_settings(self.conn)["acct_advance"]
        db.save_entry(self.conn, {"date": "2026-01-01", "category": "大明代墊", "counterparty": "大明", "lines": [
            {"account_code": "6211", "debit": 70}, {"account_code": adv, "credit": 70}]})
        db.save_entry(self.conn, {"date": "2026-01-02", "category": "薪資", "status": "未付款", "lines": [
            {"account_code": "6210", "debit": 50}, {"account_code": "2201", "credit": 50}]})
        db.save_entry(self.conn, {"date": "2026-01-03", "category": "大明代墊", "status": "已代墊／返還待確認", "lines": [
            {"account_code": "2201", "debit": 50}, {"account_code": adv, "credit": 50}]})
        ov = reports.overview(self.conn, None, None)
        ppl = {p["name"]: p["balance"] for p in ov["advances"]["people"]}
        self.assertEqual(ppl, {"大明": 120})
        self.assertEqual(sum(g["amount"] for g in ov["by_category"] if g["kind"] == "支出"), 120)
        self.assertIn(("大明代墊", "轉帳"), {(g["name"], g["kind"]) for g in ov["by_category"]})


class ApiTest(unittest.TestCase):
    """啟動真的伺服器，走一次建立公司、登入、權限。"""

    @classmethod
    def setUpClass(cls):
        from erp import server
        cls.tmp = tempfile.mkdtemp()
        db.DB_PATH = os.path.join(cls.tmp, "erp.db")
        os.environ["ERP_CONFIG"] = os.path.join(cls.tmp, "config.json")
        from erp import sync
        sync.CONFIG_PATH = os.environ["ERP_CONFIG"]
        server._open()
        cls.srv = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        cls.port = cls.srv.server_address[1]
        server.ALLOWED_HOSTS.clear()
        server.ALLOWED_HOSTS.update({f"127.0.0.1:{cls.port}"})
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()

    def call(self, path, body=None, cookie=None, method=None, headers=None):
        req = urllib.request.Request(f"http://127.0.0.1:{self.port}/api/{path}",
                                     data=json.dumps(body).encode() if body is not None else None,
                                     method=method or ("POST" if body is not None else "GET"))
        req.add_header("Content-Type", "application/json")
        for k, v in (headers or {}).items():
            req.add_header(k, v)
        if cookie:
            req.add_header("Cookie", cookie)
        try:
            with urllib.request.urlopen(req) as r:
                return r.status, json.loads(r.read() or b"{}"), r.headers.get("Set-Cookie")
        except urllib.error.HTTPError as e:
            raw = e.read() or b"{}"
            return e.code, json.loads(raw) if raw.startswith(b"{") else {}, None

    def test_flow(self):
        st, d, _ = self.call("entries")
        self.assertEqual(st, 409)
        st, d, _ = self.call("setup/create", {"company_name": "測試有限公司", "tax_id": "22099131",
                                              "username": "admin", "password": "abcd1234"})
        self.assertEqual(st, 200, d)
        self.assertEqual(self.call("entries")[0], 401)
        st, d, ck = self.call("auth/login", {"username": "admin", "password": "abcd1234"})
        self.assertEqual(st, 200)
        cookie = ck.split(";")[0]
        self.assertEqual(self.call("entries", cookie=cookie)[0], 200)
        st, d, _ = self.call("users", {"username": "viewer1", "password": "viewer123", "role": "viewer"}, cookie)
        self.assertEqual(st, 200, d)
        st, d, ck = self.call("auth/login", {"username": "viewer1", "password": "viewer123"})
        vc = ck.split(";")[0]
        self.assertEqual(self.call("entries", {"date": "2026-01-01"}, vc)[0], 403)
        self.assertEqual(self.call("users", cookie=vc)[0], 403)
        self.assertEqual(self.call("setup/create", {"company_name": "x"})[0], 409)
        # 其他網站來的請求要擋掉
        self.assertEqual(self.call("auth/status", headers={"Host": "evil.example"})[0], 403)


if __name__ == "__main__":
    unittest.main()
