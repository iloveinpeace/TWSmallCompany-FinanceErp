"""兩台電腦都改過資料時的三方合併（base＝上次同步的版本、local＝這台電腦、cloud＝雲端）。

做法：以雲端版本為底，把「這台電腦自上次同步以來的修改」一筆一筆套上去。
- 傳票用 uid 比對（每筆傳票有全世界唯一的編號），連同分錄明細、核銷關係一起比
- 科目用代號、設定用名稱、使用者用帳號、銀行明細用指紋比對
- 只有同一筆資料兩邊都改過、而且改得不一樣，才算衝突，交給使用者選
"""
from __future__ import annotations

import sqlite3

ENTRY_COLS = ["date", "description", "category", "counterparty", "unit_price", "quantity", "status", "note",
              "source", "created_at", "status_before", "created_by", "updated_by", "updated_at"]
ENTRY_META = {"updated_by", "updated_at", "created_at"}   # 比較內容時忽略
ACCOUNT_COLS = ["name", "type", "subtype", "cf", "keywords", "active"]
USER_COLS = ["display_name", "role", "pw_hash", "active", "created_at"]
BANK_COLS = ["bank_account", "date", "description", "amount", "balance", "batch", "ignored"]
LABEL = {"entries": "傳票", "accounts": "會計科目", "settings": "設定", "users": "使用者", "bank_tx": "銀行明細"}


def _cols(conn, table):
    return {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}


def load_state(conn: sqlite3.Connection) -> dict:
    conn.row_factory = sqlite3.Row
    ecols = _cols(conn, "entries")
    id2uid = {r["id"]: r["uid"] for r in conn.execute("SELECT id, uid FROM entries")} if "uid" in ecols else {}
    lines: dict[int, list] = {}
    for r in conn.execute("SELECT entry_id, account_code, debit, credit, memo FROM lines ORDER BY id"):
        lines.setdefault(r["entry_id"], []).append((r["account_code"], round(r["debit"], 2), round(r["credit"], 2), r["memo"] or ""))
    entries = {}
    if "uid" in ecols:
        for r in conn.execute("SELECT * FROM entries"):
            d = {c: (r[c] if c in r.keys() else None) for c in ENTRY_COLS}
            d["settled_by_uid"] = id2uid.get(r["settled_by"]) if "settled_by" in r.keys() else None
            d["lines"] = tuple(lines.get(r["id"], []))
            entries[r["uid"]] = d
    accounts = {r["code"]: {c: r[c] for c in ACCOUNT_COLS} for r in conn.execute("SELECT * FROM accounts")}
    settings = {r["key"]: r["value"] for r in conn.execute("SELECT key, value FROM settings")}
    users = {}
    if conn.execute("SELECT 1 FROM sqlite_master WHERE name='users'").fetchone():
        users = {r["username"].lower(): {"username": r["username"], **{c: r[c] for c in USER_COLS}}
                 for r in conn.execute("SELECT * FROM users")}
    bank = {}
    for r in conn.execute("SELECT * FROM bank_tx"):
        k = r["fingerprint"] or f"id:{r['id']}"
        bank[k] = {**{c: r[c] for c in BANK_COLS}, "entry_uid": id2uid.get(r["entry_id"])}
    return {"entries": entries, "accounts": accounts, "settings": settings, "users": users, "bank_tx": bank}


def _content(table, v):
    if v is None:
        return None
    if table == "entries":
        return {k: x for k, x in v.items() if k not in ENTRY_META}
    if table == "users":
        return {k: x for k, x in v.items() if k != "created_at"}
    return v


def _eq(table, a, b):
    return _content(table, a) == _content(table, b)


def diff3(base: dict, local: dict, cloud: dict) -> tuple[dict, list]:
    """回傳 (要套用到雲端版本上的本機修改, 衝突清單)。"""
    apply, conflicts = {}, []
    for t in ("settings", "accounts", "users", "entries", "bank_tx"):
        b, l, c = base.get(t, {}), local[t], cloud[t]
        apply[t] = {}
        for k in set(b) | set(l) | set(c):
            bv, lv, cv = b.get(k), l.get(k), c.get(k)
            if _eq(t, bv, lv):
                continue                      # 這台沒改
            if _eq(t, bv, cv) or _eq(t, lv, cv):
                if not _eq(t, lv, cv):
                    apply[t][k] = lv          # 只有這台改了
                continue
            conflicts.append({"id": f"{t}:{k}", "table": t, "key": k, "label": LABEL[t],
                              "local": describe(t, k, lv), "cloud": describe(t, k, cv), "_local": lv})
    return apply, conflicts


def describe(t, k, v) -> str:
    if v is None:
        return "（已刪除）"
    if t == "entries":
        amt = sum(x[1] for x in v["lines"])
        who = v.get("updated_by") or v.get("created_by") or ""
        return f"{v['date']} {v['description'] or '（無摘要）'} {amt:,.0f} 元｜{v['status'] or ''}" + (f"｜{who} 修改" if who else "")
    if t == "accounts":
        return f"{k} {v['name']}" + ("" if v["active"] else "（停用）")
    if t == "settings":
        return f"{k} = {v}"
    if t == "users":
        return f"{v['username']}（{v['role']}）" + ("" if v["active"] else "（停用）")
    return f"{v['date']} {v['description']} {v['amount']:,.0f}"


def apply_changes(conn: sqlite3.Connection, apply: dict, local: dict) -> dict:
    """把本機修改套到 conn（雲端版本的複本）。回傳各類別套用了幾筆。"""
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    n = {t: len(v) for t, v in apply.items()}
    with conn:
        for k, v in apply["settings"].items():
            if v is None:
                conn.execute("DELETE FROM settings WHERE key=?", (k,))
            else:
                conn.execute("INSERT OR REPLACE INTO settings(key,value) VALUES (?,?)", (k, v))
        # 本機傳票用到的科目一定要存在
        need = {ln[0] for uid, e in apply["entries"].items() if e for ln in e["lines"]}
        accts = dict(apply["accounts"])
        have = {r[0] for r in conn.execute("SELECT code FROM accounts")}
        for code in need - have:
            if code not in accts and code in local["accounts"]:
                accts[code] = local["accounts"][code]
        for code, v in accts.items():
            if v is None:
                used = conn.execute("SELECT 1 FROM lines WHERE account_code=? LIMIT 1", (code,)).fetchone()
                if used:
                    conn.execute("UPDATE accounts SET active=0 WHERE code=?", (code,))
                else:
                    conn.execute("DELETE FROM accounts WHERE code=?", (code,))
            else:
                conn.execute(
                    "INSERT INTO accounts(code," + ",".join(ACCOUNT_COLS) + ") VALUES (?" + ",?" * len(ACCOUNT_COLS) + ") "
                    "ON CONFLICT(code) DO UPDATE SET " + ",".join(f"{c}=excluded.{c}" for c in ACCOUNT_COLS),
                    [code] + [v[c] for c in ACCOUNT_COLS])
        for k, v in apply["users"].items():
            if v is None:
                conn.execute("DELETE FROM users WHERE username=? COLLATE NOCASE", (k,))
            else:
                conn.execute(
                    "INSERT INTO users(username," + ",".join(USER_COLS) + ") VALUES (?" + ",?" * len(USER_COLS) + ") "
                    "ON CONFLICT(username) DO UPDATE SET " + ",".join(f"{c}=excluded.{c}" for c in USER_COLS if c != "created_at"),
                    [v["username"]] + [v[c] for c in USER_COLS])

        # 傳票：記下目前的核銷關係（用 uid），套用後再換回新的 id
        id2uid = {r[0]: r[1] for r in conn.execute("SELECT id, uid FROM entries")}
        settled = {r[1]: id2uid.get(r[0]) for r in conn.execute("SELECT settled_by, uid FROM entries")}
        bank_link = {r[0]: id2uid.get(r[1]) for r in conn.execute("SELECT id, entry_id FROM bank_tx")}
        for uid, e in apply["entries"].items():
            conn.execute("DELETE FROM entries WHERE uid=?", (uid,))
            settled.pop(uid, None)
            if e is None:
                continue
            cur = conn.execute(
                "INSERT INTO entries(uid," + ",".join(ENTRY_COLS) + ") VALUES (?" + ",?" * len(ENTRY_COLS) + ")",
                [uid] + [e[c] for c in ENTRY_COLS])
            conn.executemany("INSERT INTO lines(entry_id,account_code,debit,credit,memo) VALUES (?,?,?,?,?)",
                             [(cur.lastrowid,) + tuple(ln) for ln in e["lines"]])
            settled[uid] = e["settled_by_uid"]
        uid2id = {r[1]: r[0] for r in conn.execute("SELECT id, uid FROM entries")}
        for uid, by in settled.items():
            conn.execute("UPDATE entries SET settled_by=? WHERE uid=?", (uid2id.get(by) if by else None, uid))
        for bid, euid in bank_link.items():
            conn.execute("UPDATE bank_tx SET entry_id=? WHERE id=?", (uid2id.get(euid) if euid else None, bid))

        for k, v in apply["bank_tx"].items():
            if k.startswith("id:"):
                if v is not None:
                    conn.execute("INSERT INTO bank_tx(" + ",".join(BANK_COLS) + ",entry_id) VALUES (" + ",".join("?" * len(BANK_COLS)) + ",?)",
                                 [v[c] for c in BANK_COLS] + [uid2id.get(v["entry_uid"])])
                continue
            conn.execute("DELETE FROM bank_tx WHERE fingerprint=?", (k,))
            if v is not None:
                conn.execute("INSERT INTO bank_tx(" + ",".join(BANK_COLS) + ",fingerprint,entry_id) VALUES (" +
                             ",".join("?" * len(BANK_COLS)) + ",?,?)",
                             [v[c] for c in BANK_COLS] + [k, uid2id.get(v["entry_uid"])])
    return n


def merge(base_path: str | None, local_conn: sqlite3.Connection, cloud_path: str, choices: dict | None = None) -> dict:
    """把本機修改合併進 cloud_path 這個檔案（就地修改）。

    choices：{衝突 id: "local" 或 "cloud"}。有衝突但沒有選擇時不修改檔案，回傳 conflicts。
    """
    empty = {"entries": {}, "accounts": {}, "settings": {}, "users": {}, "bank_tx": {}}
    if base_path:
        b = sqlite3.connect(f"file:{base_path}?mode=ro", uri=True)
        try:
            base = load_state(b)
        finally:
            b.close()
    else:
        base = empty
    local = load_state(local_conn)
    c = sqlite3.connect(cloud_path)
    try:
        cloud = load_state(c)
        apply, conflicts = diff3(base, local, cloud)
        choices = choices or {}
        pending = [x for x in conflicts if x["id"] not in choices]
        if pending:
            return {"conflicts": [{k: v for k, v in x.items() if not k.startswith("_")} for x in conflicts], "applied": {}}
        for x in conflicts:
            if choices[x["id"]] == "local":
                apply[x["table"]][x["key"]] = x["_local"]
        applied = apply_changes(c, apply, local)
        return {"conflicts": [], "applied": applied, "resolved": len(conflicts)}
    finally:
        c.close()
