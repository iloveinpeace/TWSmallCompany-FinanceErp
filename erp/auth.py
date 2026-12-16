"""帳號、密碼與登入工作階段。

- 密碼用 PBKDF2-HMAC-SHA256（Python 內建）加鹽雜湊後才存進資料庫，資料庫裡看不到原本的密碼。
- 帳號存在公司的資料庫裡，所以會跟著雲端同步到每一台電腦，大家用同一組帳號登入。
- 登入後的工作階段（session）只存在這台電腦的記憶體，程式關掉就失效。
"""
from __future__ import annotations

import hashlib
import hmac
import os
import re
import secrets
import threading
import time

ROLES = {"admin": "管理員", "accountant": "記帳", "viewer": "唯讀"}
PBKDF2_ROUNDS = 240_000
SESSION_IDLE = 8 * 3600          # 閒置 8 小時自動登出
MAX_FAILS, LOCK_SECONDS = 5, 300  # 連續打錯 5 次暫停 5 分鐘


# ---------------------------------------------------------------- 密碼

def hash_password(password: str) -> str:
    salt = os.urandom(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, PBKDF2_ROUNDS)
    return f"pbkdf2_sha256${PBKDF2_ROUNDS}${salt.hex()}${dk.hex()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        algo, rounds, salt, digest = stored.split("$")
        if algo != "pbkdf2_sha256":
            return False
        dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), bytes.fromhex(salt), int(rounds))
        return hmac.compare_digest(dk.hex(), digest)
    except (ValueError, AttributeError):
        return False


def check_password_rule(password: str) -> None:
    if len(password or "") < 8:
        raise ValueError("密碼至少要 8 個字元")
    if password.isdigit() and len(set(password)) <= 2:
        raise ValueError("密碼太簡單了，請換一個")


def check_username(username: str) -> str:
    u = (username or "").strip()
    if not re.fullmatch(r"[A-Za-z0-9_.@-]{3,32}", u):
        raise ValueError("帳號要 3～32 個字，只能用英文、數字和 _ . @ -")
    return u


def check_tax_id(tax_id: str) -> str:
    """統一編號檢查碼（財政部規則，檢查碼可被 5 整除；第 7 碼是 7 時有兩種算法）。空白表示不填。"""
    t = (tax_id or "").strip()
    if not t:
        return ""
    if not re.fullmatch(r"\d{8}", t):
        raise ValueError("統一編號要是 8 位數字")
    weights = [1, 2, 1, 2, 1, 2, 4, 1]
    total = 0
    for d, w in zip(t, weights):
        p = int(d) * w
        total += p // 10 + p % 10
    if total % 5 == 0 or (t[6] == "7" and (total + 1) % 5 == 0):
        return t
    raise ValueError("統一編號的檢查碼不對，請再確認一次")


# ---------------------------------------------------------------- 使用者

def _public(row) -> dict:
    d = dict(row)
    d.pop("pw_hash", None)
    d["role_name"] = ROLES.get(d["role"], d["role"])
    return d


def list_users(conn) -> list[dict]:
    return [_public(r) for r in conn.execute("SELECT * FROM users ORDER BY id")]


def get_user(conn, user_id: int) -> dict | None:
    r = conn.execute("SELECT * FROM users WHERE id=?", (user_id,)).fetchone()
    return _public(r) if r else None


def create_user(conn, username: str, password: str, role: str, display_name: str = "") -> int:
    username = check_username(username)
    if role not in ROLES:
        raise ValueError("角色只能是管理員、記帳或唯讀")
    check_password_rule(password)
    if conn.execute("SELECT 1 FROM users WHERE username=?", (username,)).fetchone():
        raise ValueError(f"帳號 {username} 已經有人用了")
    cur = conn.execute(
        "INSERT INTO users(username, display_name, role, pw_hash) VALUES (?,?,?,?)",
        (username, (display_name or "").strip() or username, role, hash_password(password)))
    conn.commit()
    return cur.lastrowid


def _active_admins(conn, excluding: int | None = None) -> int:
    return conn.execute("SELECT COUNT(*) FROM users WHERE role='admin' AND active=1 AND id<>?",
                        (excluding or -1,)).fetchone()[0]


def update_user(conn, user_id: int, data: dict) -> dict:
    u = conn.execute("SELECT * FROM users WHERE id=?", (user_id,)).fetchone()
    if not u:
        raise ValueError("找不到這個帳號")
    role = data.get("role", u["role"])
    active = int(data.get("active", u["active"]))
    if role not in ROLES:
        raise ValueError("角色只能是管理員、記帳或唯讀")
    if u["role"] == "admin" and (role != "admin" or not active) and not _active_admins(conn, user_id):
        raise ValueError("至少要保留一個啟用中的管理員")
    conn.execute("UPDATE users SET display_name=?, role=?, active=? WHERE id=?",
                 ((data.get("display_name") or u["display_name"]).strip(), role, active, user_id))
    if data.get("password"):
        check_password_rule(data["password"])
        conn.execute("UPDATE users SET pw_hash=? WHERE id=?", (hash_password(data["password"]), user_id))
    conn.commit()
    SESSIONS.drop_user(user_id) if (not active or data.get("password")) else None
    return get_user(conn, user_id)


def change_own_password(conn, user_id: int, old: str, new: str) -> None:
    u = conn.execute("SELECT pw_hash FROM users WHERE id=?", (user_id,)).fetchone()
    if not u or not verify_password(old or "", u["pw_hash"]):
        raise ValueError("目前的密碼不對")
    check_password_rule(new)
    conn.execute("UPDATE users SET pw_hash=? WHERE id=?", (hash_password(new), user_id))
    conn.commit()


def reset_password(conn, username: str, password: str) -> None:
    """給命令列「忘記密碼」用：直接重設，不需要舊密碼（要能碰到這台電腦才做得到）。"""
    check_password_rule(password)
    n = conn.execute("UPDATE users SET pw_hash=?, active=1 WHERE username=?",
                     (hash_password(password), username)).rowcount
    if not n:
        raise ValueError(f"找不到帳號 {username}")
    conn.commit()


# ---------------------------------------------------------------- 登入

class _Fails:
    def __init__(self):
        self.lock = threading.Lock()
        self.data: dict[str, list] = {}

    def check(self, key: str) -> None:
        with self.lock:
            n, until = self.data.get(key, [0, 0.0])
            if until > time.time():
                raise ValueError(f"密碼錯太多次，請 {int(until - time.time()) // 60 + 1} 分鐘後再試")

    def fail(self, key: str) -> None:
        with self.lock:
            n, _ = self.data.get(key, [0, 0.0])
            n += 1
            self.data[key] = [0, time.time() + LOCK_SECONDS] if n >= MAX_FAILS else [n, 0.0]

    def ok(self, key: str) -> None:
        with self.lock:
            self.data.pop(key, None)


FAILS = _Fails()


def login(conn, username: str, password: str) -> dict:
    key = (username or "").strip().lower()
    FAILS.check(key)
    u = conn.execute("SELECT * FROM users WHERE username=?", ((username or "").strip(),)).fetchone()
    # 帳號不存在時也做一次雜湊，讓回應時間一樣，不會洩漏帳號是否存在
    ok = verify_password(password or "", u["pw_hash"] if u else hash_password("x" * 8))
    if not u or not ok or not u["active"]:
        FAILS.fail(key)
        raise ValueError("帳號或密碼不對" if not u or not ok else "這個帳號已停用")
    FAILS.ok(key)
    conn.execute("UPDATE users SET last_login=datetime('now','localtime') WHERE id=?", (u["id"],))
    conn.commit()
    return _public(u)


class Sessions:
    def __init__(self):
        self.lock = threading.Lock()
        self.data: dict[str, dict] = {}

    def create(self, user_id: int) -> str:
        token = secrets.token_urlsafe(32)
        with self.lock:
            self.data[token] = {"user_id": user_id, "seen": time.time()}
        return token

    def get(self, token: str | None) -> int | None:
        if not token:
            return None
        with self.lock:
            s = self.data.get(token)
            if not s:
                return None
            if time.time() - s["seen"] > SESSION_IDLE:
                self.data.pop(token, None)
                return None
            s["seen"] = time.time()
            return s["user_id"]

    def drop(self, token: str | None) -> None:
        with self.lock:
            self.data.pop(token or "", None)

    def drop_user(self, user_id: int) -> None:
        with self.lock:
            for t in [t for t, s in self.data.items() if s["user_id"] == user_id]:
                self.data.pop(t, None)


SESSIONS = Sessions()
