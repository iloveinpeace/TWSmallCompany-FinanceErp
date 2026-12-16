"""自動更新測試：用假的 GitHub 版本資訊和 zip，不連網路。"""
import io
import json
import os
import sys
import tempfile
import unittest
import zipfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from erp import updater  # noqa: E402


def make_app(root, version, extra=None):
    os.makedirs(os.path.join(root, "erp"), exist_ok=True)
    with open(os.path.join(root, "erp", "__init__.py"), "w") as f:
        f.write(f'__version__ = "{version}"\n')
    for name, text in {"run.py": "print('run')\n", "requirements.txt": "openpyxl>=3.1\n",
                       "start.command": "#!/bin/bash\n", **(extra or {})}.items():
        with open(os.path.join(root, name), "w") as f:
            f.write(text)


def make_zip(version, extra=None):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        top = "owner-repo-abc/"
        z.writestr(top + "erp/__init__.py", f'__version__ = "{version}"\n')
        z.writestr(top + "run.py", "print('new run')\n")
        z.writestr(top + "requirements.txt", "openpyxl>=3.1\n")
        z.writestr(top + "start.command", "#!/bin/bash\n")
        for k, v in (extra or {}).items():
            z.writestr(top + k, v)
    return buf.getvalue()


class UpdaterTest(unittest.TestCase):
    def setUp(self):
        self.app = tempfile.mkdtemp()
        make_app(self.app, "1.0.0")
        os.makedirs(os.path.join(self.app, "data"))
        with open(os.path.join(self.app, "data", "erp.db"), "w") as f:
            f.write("DATA")
        with open(os.path.join(self.app, "config.json"), "w") as f:
            json.dump({"role": "editor"}, f)
        os.environ["ERP_CONFIG"] = os.path.join(self.app, "config.json")
        self._orig = (updater.latest_release, updater._get)
        os.environ.pop("ERP_NO_UPDATE", None)

    def tearDown(self):
        updater.latest_release, updater._get = self._orig
        os.environ.pop("ERP_CONFIG", None)

    def fake(self, version, zipdata):
        updater.latest_release = lambda repo: {"version": version, "zip_url": "x", "notes": "說明", "name": version}
        updater._get = lambda url, binary=False: zipdata

    def test_updates_code_keeps_data(self):
        self.fake("1.1.0", make_zip("1.1.0", {"NEW.txt": "new"}))
        r = updater.check_and_update(self.app)
        self.assertEqual(r["action"], "updated", r)
        self.assertEqual(updater.local_version(self.app), "1.1.0")
        self.assertTrue(os.path.exists(os.path.join(self.app, "NEW.txt")))
        with open(os.path.join(self.app, "data", "erp.db")) as f:
            self.assertEqual(f.read(), "DATA")
        with open(os.path.join(self.app, "config.json")) as f:
            self.assertEqual(json.load(f)["role"], "editor")
        self.assertTrue(os.access(os.path.join(self.app, "start.command"), os.X_OK))
        # 換回舊版
        updater.rollback(self.app, r["backup"])
        self.assertEqual(updater.local_version(self.app), "1.0.0")
        self.assertFalse(os.path.exists(os.path.join(self.app, "NEW.txt")))

    def test_no_release_uses_main_branch(self):
        import base64
        import urllib.error
        zipdata = make_zip("1.2.0", {"CHANGELOG.md": "# 更新紀錄\n\n## 1.2.0（2026-12-16）\n- 新功能A\n\n## 1.1.0\n- 舊的\n"})
        init = base64.b64encode(b'__version__ = "1.2.0"\n').decode()
        calls = []

        def get(url, binary=False):
            calls.append(url)
            if url.endswith("/releases/latest"):
                raise urllib.error.HTTPError(url, 404, "nf", {}, None)
            if "/contents/erp/__init__.py" in url:
                return {"content": init}
            if url.endswith("/zipball/main"):
                return zipdata
            raise AssertionError(url)
        updater.latest_release = self._orig[0]
        updater._get = get
        r = updater.check_and_update(self.app)
        self.assertEqual(r["action"], "updated", r)
        self.assertEqual(updater.local_version(self.app), "1.2.0")
        self.assertIn("新功能A", r["notes"])
        self.assertNotIn("舊的", r["notes"])
        # 再開一次：main 跟本機一樣，不再下載
        calls.clear()
        r = updater.check_and_update(self.app)
        self.assertEqual(r["action"], "latest", r)
        self.assertFalse(any(u.endswith("/zipball/main") for u in calls))

    def test_same_version_does_nothing(self):
        self.fake("1.0.0", b"")
        self.assertEqual(updater.check_and_update(self.app)["action"], "latest")

    def test_bad_zip_keeps_old_version(self):
        self.fake("1.2.0", make_zip("9.9.9"))     # 版本號對不上
        r = updater.check_and_update(self.app)
        self.assertEqual(r["action"], "failed")
        self.assertEqual(updater.local_version(self.app), "1.0.0")

    def test_zip_slip_rejected(self):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            z.writestr("top/../../evil.txt", "x")
        self.fake("1.2.0", buf.getvalue())
        self.assertEqual(updater.check_and_update(self.app)["action"], "failed")

    def test_offline(self):
        def boom(repo):
            raise OSError("no network")
        updater.latest_release = boom
        self.assertEqual(updater.check_and_update(self.app)["action"], "skip")

    def test_disabled_and_git(self):
        with open(os.path.join(self.app, "config.json"), "w") as f:
            json.dump({"auto_update": False}, f)
        self.assertEqual(updater.check_and_update(self.app)["action"], "skip")
        os.remove(os.path.join(self.app, "config.json"))
        os.makedirs(os.path.join(self.app, ".git"))
        self.assertEqual(updater.check_and_update(self.app)["action"], "skip")

    def test_version_compare(self):
        self.assertLess(updater.parse("1.9.0"), updater.parse("1.10.0"))
        self.assertEqual(updater.parse("v2"), (2, 0, 0))


if __name__ == "__main__":
    unittest.main()
