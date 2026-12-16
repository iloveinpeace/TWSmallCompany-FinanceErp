"""雲端同步與合併測試：兩台電腦共用一個雲端資料夾。執行：python3 -m unittest discover -s tests"""
import os
import sys
import tempfile
import threading
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from erp import auth, coa, db, sync  # noqa: E402


class Machine:
    """模擬一台電腦：自己的資料庫、自己的 config.json。"""

    def __init__(self, root, name, cloud):
        self.dir = os.path.join(root, name)
        os.makedirs(self.dir)
        self.db_path = os.path.join(self.dir, "erp.db")
        self.cfg_path = os.path.join(self.dir, "config.json")
        self.conn = None
        self.lock = threading.RLock()
        self.open()
        self.syncer = sync.Syncer(lambda: self.conn, self.reopen, self.lock, self.db_path)
        self.cloud = cloud
        self.name = name

    def use(self):
        sync.CONFIG_PATH = self.cfg_path
        return self

    def open(self):
        self.conn = db.connect(self.db_path)
        db.init_db(self.conn, self.db_path)

    def reopen(self, action):
        self.conn.close()
        try:
            action()
        finally:
            self.open()

    def enable(self, role="editor"):
        self.use()
        sync.update_config(role=role, cloud_dir=self.cloud, device_name=self.name, dirty=role == "editor")
        return self.syncer.sync()

    def write(self, fn):
        self.use()
        r = fn(self.conn)
        self.syncer.mark_dirty()
        return r

    def sync(self, choices=None):
        self.use()
        return self.syncer.sync(choices=choices)

    def descs(self):
        return sorted(r[0] for r in self.conn.execute("SELECT description FROM entries"))


def entry(desc, amt, **kw):
    return {"date": "2026-12-01", "description": desc, "status": kw.pop("status", "已付款"), "lines": [
        {"account_code": kw.pop("debit", "6289"), "debit": amt}, {"account_code": kw.pop("credit", "1103-01"), "credit": amt}], **kw}


class SyncTest(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp()
        self.cloud = os.path.join(self.root, "cloud")
        os.makedirs(self.cloud)
        self.a = Machine(self.root, "A", self.cloud).use()
        coa.apply_chart(self.a.conn, coa.builtin_chart("basic"))
        auth.create_user(self.a.conn, "admin", "abcd1234", "admin")
        self.z = db.save_entry(self.a.conn, entry("Z", 100))
        self.assertEqual(self.a.enable()["state"], "idle")
        self.b = Machine(self.root, "B", self.cloud)
        self.b.use()
        sync.update_config(role="editor", cloud_dir=self.cloud, device_name="B")
        self.b.syncer.sync(mode="pull")
        self.assertEqual(self.b.descs(), ["Z"])

    def tearDown(self):
        for m in (self.a, self.b):
            m.conn.close()

    def test_only_one_side_changed(self):
        self.a.write(lambda c: db.save_entry(c, entry("A1", 10)))
        self.assertIn("上傳", self.a.sync()["message"])
        self.assertIn("下載", self.b.sync()["message"])
        self.assertEqual(self.b.descs(), ["A1", "Z"])

    def test_merge_without_conflict(self):
        self.a.write(lambda c: db.save_entry(c, entry("A1", 10)))
        self.b.write(lambda c: db.save_entry(c, entry("B1", 20)))
        self.b.write(lambda c: db.set_settings(c, {"currency": "元"}))
        self.a.sync()
        st = self.b.sync()
        self.assertEqual(st["state"], "idle", st)
        self.assertEqual(self.b.descs(), ["A1", "B1", "Z"])
        self.a.sync()
        self.assertEqual(self.a.descs(), ["A1", "B1", "Z"])
        self.assertEqual(db.get_settings(self.a.conn)["currency"], "元")

    def test_conflict_and_choice(self):
        bz = self.b.conn.execute("SELECT id FROM entries WHERE description='Z'").fetchone()[0]
        self.a.write(lambda c: db.save_entry(c, entry("Z-A", 111), self.z))
        self.b.write(lambda c: db.save_entry(c, entry("Z-B", 222), bz))
        self.a.sync()
        st = self.b.sync()
        self.assertEqual(st["state"], "conflict")
        self.assertEqual(len(st["conflicts"]), 1)
        self.assertEqual(self.b.descs(), ["Z-B"])          # 還沒選之前不動本機資料
        st = self.b.sync({st["conflicts"][0]["id"]: "cloud"})
        self.assertEqual(st["state"], "idle", st)
        self.assertEqual(self.b.descs(), ["Z-A"])
        self.a.sync()
        self.assertEqual(self.a.descs(), ["Z-A"])

    def test_delete_vs_untouched(self):
        self.a.write(lambda c: db.delete_entry(c, self.z))
        self.b.write(lambda c: db.save_entry(c, entry("B1", 20)))
        self.a.sync()
        self.b.sync()
        self.assertEqual(self.b.descs(), ["B1"])

    def test_settlement_survives_merge(self):
        """B 新增一筆未付款和沖銷它的付款，合併到雲端後核銷關係還在。"""
        self.a.write(lambda c: db.save_entry(c, entry("A1", 10)))

        def b_work(c):
            ap = db.save_entry(c, entry("未付印刷費", 500, credit="2171-99", status="未付款"))
            pay = db.save_entry(c, {**entry("付印刷費", 500, debit="2171-99"), "settles": [ap]})
            return ap, pay
        self.b.write(b_work)
        self.a.sync()
        self.assertEqual(self.b.sync()["state"], "idle")
        self.a.sync()
        row = self.a.conn.execute(
            "SELECT e.status, p.description FROM entries e JOIN entries p ON p.id=e.settled_by "
            "WHERE e.description='未付印刷費'").fetchone()
        self.assertEqual(tuple(row), (db.SETTLED_STATUS, "付印刷費"))

    def test_presence(self):
        sync.heartbeat(sync.update_config(), "admin")
        self.a.use()
        others = sync.others_online(sync.load_config())
        self.assertEqual([o["device_name"] for o in others], ["B"])

    def test_cloud_file_mid_sync_is_rejected(self):
        self.a.write(lambda c: db.save_entry(c, entry("A1", 10)))
        self.a.sync()
        with open(os.path.join(self.cloud, "erp.db"), "ab") as f:   # 模擬雲端硬碟還沒同步完
            f.write(b"x")
        st = self.b.sync()
        self.assertEqual(st["state"], "error")
        self.assertIn("還在同步", st["message"])
        self.assertEqual(self.b.descs(), ["Z"])


if __name__ == "__main__":
    unittest.main()
