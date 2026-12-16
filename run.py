"""啟動台灣小公司財務 ERP。

    python3 run.py [--port 8765] [--no-browser]
    python3 run.py --reset-password 帳號      忘記密碼時，在這台電腦上重設
"""
import argparse
import getpass
import sys

from erp import __version__, server


def reset_password(username: str) -> int:
    from erp import auth, db

    conn = db.connect()
    db.init_db(conn)
    pw = getpass.getpass(f"請輸入 {username} 的新密碼（至少 8 個字元）：")
    if pw != getpass.getpass("再輸入一次："):
        print("兩次輸入的密碼不一樣，沒有變更。")
        return 1
    try:
        auth.reset_password(conn, username, pw)
    except ValueError as e:
        print(e)
        return 1
    print(f"已重設 {username} 的密碼。如果有開雲端同步，下次在這台電腦記帳後會一起上傳。")
    return 0


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=f"台灣小公司財務 ERP {__version__}")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--no-browser", action="store_true")
    ap.add_argument("--reset-password", metavar="帳號", help="重設某個帳號的密碼")
    ap.add_argument("--version", action="version", version=__version__)
    a = ap.parse_args()
    if a.reset_password:
        sys.exit(reset_password(a.reset_password))
    server.run(a.host, a.port, not a.no_browser)
