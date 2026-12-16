"""資料庫：SQLite 結構、版本升級（migration）與基本存取。"""
from __future__ import annotations

import os
import re
import sqlite3

DB_PATH = os.environ.get(
    "ERP_DB", os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data", "erp.db")
)

SCHEMA = """
CREATE TABLE IF NOT EXISTS settings (
    key   TEXT PRIMARY KEY,
    value TEXT
);

-- 會計科目
-- type: asset 資產 / liability 負債 / equity 權益 / revenue 收入 / expense 費用
-- cf: 現金流量分類 cash 現金本身 / operating 營業 / investing 投資 / financing 籌資
CREATE TABLE IF NOT EXISTS accounts (
    code      TEXT PRIMARY KEY,
    name      TEXT NOT NULL,
    type      TEXT NOT NULL CHECK (type IN ('asset','liability','equity','revenue','expense')),
    subtype   TEXT NOT NULL DEFAULT '',
    cf        TEXT NOT NULL DEFAULT 'operating',
    keywords  TEXT NOT NULL DEFAULT '',
    active    INTEGER NOT NULL DEFAULT 1
);

-- 傳票（分錄表頭），欄位對齊現有 Excel：款項分類、列報人／單位、支出項目、單價、數量、款項狀態、憑證／備註
CREATE TABLE IF NOT EXISTS entries (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    date         TEXT NOT NULL,
    description  TEXT NOT NULL DEFAULT '',
    category     TEXT NOT NULL DEFAULT '',
    counterparty TEXT NOT NULL DEFAULT '',
    unit_price   REAL,
    quantity     REAL,
    status       TEXT NOT NULL DEFAULT '',
    note         TEXT NOT NULL DEFAULT '',
    source       TEXT NOT NULL DEFAULT 'manual',
    created_at   TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);

-- 分錄明細（借貸）
CREATE TABLE IF NOT EXISTS lines (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    entry_id     INTEGER NOT NULL REFERENCES entries(id) ON DELETE CASCADE,
    account_code TEXT NOT NULL REFERENCES accounts(code),
    debit        REAL NOT NULL DEFAULT 0,
    credit       REAL NOT NULL DEFAULT 0,
    memo         TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_lines_entry ON lines(entry_id);
CREATE INDEX IF NOT EXISTS idx_lines_acct ON lines(account_code);

-- 使用者帳號（role：admin 管理員／accountant 記帳／viewer 唯讀），密碼只存 PBKDF2 雜湊
CREATE TABLE IF NOT EXISTS users (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    username     TEXT NOT NULL UNIQUE COLLATE NOCASE,
    display_name TEXT NOT NULL DEFAULT '',
    role         TEXT NOT NULL CHECK (role IN ('admin','accountant','viewer')),
    pw_hash      TEXT NOT NULL,
    active       INTEGER NOT NULL DEFAULT 1,
    created_at   TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    last_login   TEXT
);

-- 匯入的銀行明細
CREATE TABLE IF NOT EXISTS bank_tx (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    bank_account TEXT NOT NULL,
    date         TEXT NOT NULL,
    description  TEXT NOT NULL DEFAULT '',
    amount       REAL NOT NULL,           -- 正數＝存入，負數＝支出
    balance      REAL,
    batch        TEXT NOT NULL DEFAULT '',
    entry_id     INTEGER REFERENCES entries(id) ON DELETE SET NULL,
    ignored      INTEGER NOT NULL DEFAULT 0,
    fingerprint  TEXT UNIQUE
);
"""

DEFAULT_SETTINGS = {
    "company_name": "",
    "tax_id": "",
    "owner_name": "",
    "fiscal_start_month": "1",
    "currency": "新臺幣元",
    "default_bank_account": "1103-01",
    "acct_expense_default": "6289",
    "acct_income_default": "4111-99",
    "acct_ap": "2171-99",
    "acct_advance": "2219",
    "acct_salary_payable": "2201",
    "acct_retained": "3351",
    "categories": "一般支出,薪資,代墊,收入",
    "statuses": "已付款,未付款,已代墊／返還待確認,付款／核銷待確認,已收款,未收款",
}


def connect(path: str | None = None) -> sqlite3.Connection:
    path = path or DB_PATH
    os.makedirs(os.path.dirname(path), exist_ok=True)
    conn = sqlite3.connect(path, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


SCHEMA_VERSION = 3


def _migrate(conn) -> None:
    """依 PRAGMA user_version 逐步升級資料表結構。每一步都只新增，不刪資料。"""
    v = conn.execute("PRAGMA user_version").fetchone()[0]
    cols = {r[1] for r in conn.execute("PRAGMA table_info(entries)")}
    if v < 1:
        if "settled_by" not in cols:   # 核銷：被哪一筆付款分錄沖銷、沖銷前的狀態
            conn.execute("ALTER TABLE entries ADD COLUMN settled_by INTEGER")
            conn.execute("ALTER TABLE entries ADD COLUMN status_before TEXT")
        conn.execute("PRAGMA user_version = 1")
    if v < 2:
        # uid：每筆傳票全世界唯一的編號（之後兩台電腦合併資料用）；建立／修改者與時間
        for col in ("uid", "created_by", "updated_by", "updated_at"):
            if col not in cols:
                conn.execute(f"ALTER TABLE entries ADD COLUMN {col} TEXT")
        conn.execute("UPDATE entries SET uid=lower(hex(randomblob(16))) WHERE uid IS NULL OR uid=''")
        conn.execute("UPDATE entries SET updated_at=created_at WHERE updated_at IS NULL")
        conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_entries_uid ON entries(uid)")
        conn.execute("PRAGMA user_version = 2")
    if v < 3:
        _move_status_out_of_category(conn)
        conn.execute("PRAGMA user_version = 3")


# 「款項分類」是這筆錢的用途（一般支出、薪資、代墊、收入…）；
# 「款項狀態」是付款進度（已付款、未付款、待核銷…）。兩者分開記，統計才不會重複或打架。
_STATUS_RE = re.compile(r"^(已|未)(付|收)款|待確認|待核銷|核銷|支付命令")


def is_status_word(s: str) -> bool:
    return bool(s) and bool(_STATUS_RE.search(s))


def default_category(kind: str) -> str:
    return {"支出": "一般支出", "收入": "收入"}.get(kind, "")


def _entry_kind(conn, codes: list[str]) -> str:
    if not codes:
        return ""
    q = ",".join("?" * len(codes))
    types = {r[0] for r in conn.execute(f"SELECT type FROM accounts WHERE code IN ({q})", codes)}
    if "expense" in types and "revenue" not in types:
        return "支出"
    if "revenue" in types and "expense" not in types:
        return "收入"
    return ""


def split_category_status(conn, category: str, status: str, codes: list[str]) -> tuple[str, str]:
    """分類欄填的是狀態（例如「未付款」）時，搬到狀態欄，分類改成依收支判斷的預設分類。"""
    if not is_status_word(category):
        return category, status
    return default_category(_entry_kind(conn, codes)), status or category


def _move_status_out_of_category(conn) -> None:
    rows = conn.execute("SELECT id, category, status FROM entries WHERE category<>''").fetchall()
    for eid, cat, st in rows:
        if not is_status_word(cat):
            continue
        codes = [r[0] for r in conn.execute("SELECT account_code FROM lines WHERE entry_id=?", (eid,))]
        new_cat, new_st = split_category_status(conn, cat, st or "", codes)
        conn.execute("UPDATE entries SET category=?, status=? WHERE id=?", (new_cat, new_st, eid))
    r = conn.execute("SELECT value FROM settings WHERE key='categories'").fetchone()
    if r:
        cats = [c.strip() for c in (r[0] or "").split(",") if c.strip()]
        keep = [c for c in cats if not is_status_word(c)]
        if keep != cats:
            conn.execute("UPDATE settings SET value=? WHERE key='categories'", (",".join(keep),))


def init_db(conn: sqlite3.Connection, path: str | None = None) -> str:
    """建立資料表、升級舊版結構。空白資料庫不放科目表，由第一次啟動精靈選擇。"""
    from . import coa

    path = path or DB_PATH
    v = conn.execute("PRAGMA user_version").fetchone()[0]
    has_data = conn.execute("SELECT COUNT(*) FROM sqlite_master WHERE type='table' AND name='entries'").fetchone()[0]
    if has_data and v < SCHEMA_VERSION:
        coa.backup_db(path, f"before_schema_v{SCHEMA_VERSION}")
    conn.executescript(SCHEMA)
    _migrate(conn)
    msg = ""
    if coa.is_old_default_chart(conn):
        bk = coa.backup_db(path, "before_chart_upgrade")
        r = coa.apply_chart(conn, coa.builtin_chart("full"), migrate_old=True)
        msg = f"已換成完整會計科目表（{r['total']} 個科目），{r['moved_lines']} 行分錄已轉到新科目。原資料備份在 {bk}"
    for k, v in DEFAULT_SETTINGS.items():
        conn.execute("INSERT OR IGNORE INTO settings(key,value) VALUES (?,?)", (k, v))
    conn.commit()
    return msg


def setup_state(conn) -> str:
    """new＝全新空白（要跑建立公司精靈）；upgrade＝舊版資料、還沒有帳號；ready＝可以登入。"""
    if conn.execute("SELECT COUNT(*) FROM users").fetchone()[0]:
        return "ready"
    has_data = conn.execute("SELECT COUNT(*) FROM accounts").fetchone()[0] or \
        conn.execute("SELECT COUNT(*) FROM entries").fetchone()[0]
    return "upgrade" if has_data else "new"


ACCT_SETTING_KEYS = ["default_bank_account", "acct_expense_default", "acct_income_default", "acct_ap",
                     "acct_advance", "acct_salary_payable", "acct_retained"]


def fix_default_settings(conn) -> None:
    """預設科目在科目表裡找不到時（例如匯入自己的科目表），改用同一個 4 碼科目或同類的第一個科目。"""
    codes = {r[0]: r[1] for r in conn.execute("SELECT code, cf FROM accounts WHERE active=1")}
    st = get_settings(conn)
    for k in ACCT_SETTING_KEYS:
        cur = st.get(k, "")
        if cur in codes:
            continue
        base = cur.split("-")[0]
        alt = base if base in codes else next((c for c in sorted(codes) if c.startswith(base)), "")
        if not alt and k == "default_bank_account":
            alt = next((c for c in sorted(codes) if codes[c] == "cash" and c.startswith("1103")), "") or \
                next((c for c in sorted(codes) if codes[c] == "cash"), "")
        if alt:
            conn.execute("INSERT OR REPLACE INTO settings(key,value) VALUES (?,?)", (k, alt))
    conn.commit()


def get_settings(conn) -> dict:
    return {r["key"]: r["value"] for r in conn.execute("SELECT key,value FROM settings")}


def set_settings(conn, data: dict) -> None:
    for k, v in data.items():
        conn.execute("INSERT OR REPLACE INTO settings(key,value) VALUES (?,?)", (k, str(v)))
    conn.commit()


def accounts(conn, include_inactive: bool = False) -> list[dict]:
    """科目清單。parent＝上層科目（子目才有），has_children＝底下有子目（統制科目）。"""
    sql = "SELECT * FROM accounts" + ("" if include_inactive else " WHERE active=1") + " ORDER BY code"
    rows = [dict(r) for r in conn.execute(sql)]
    parents = {r["code"].split("-")[0] for r in rows if "-" in r["code"]}
    for r in rows:
        r["parent"] = r["code"].split("-")[0] if "-" in r["code"] else ""
        r["has_children"] = int(r["code"] in parents)
    return rows


def accounts_list(conn) -> list[dict]:
    return [dict(r) for r in conn.execute("SELECT * FROM accounts")]


def account_usage(conn) -> dict:
    """各科目最近一年被用過幾次（快速記帳排序用）。"""
    return {r[0]: r[1] for r in conn.execute(
        "SELECT l.account_code, COUNT(*) FROM lines l JOIN entries e ON e.id=l.entry_id "
        "WHERE e.date >= date('now','-365 days') GROUP BY 1")}


def save_account(conn, a: dict) -> None:
    conn.execute(
        """INSERT INTO accounts(code,name,type,subtype,cf,keywords,active) VALUES (?,?,?,?,?,?,?)
           ON CONFLICT(code) DO UPDATE SET name=excluded.name,type=excluded.type,subtype=excluded.subtype,
           cf=excluded.cf,keywords=excluded.keywords,active=excluded.active""",
        (
            a["code"].strip(), a["name"].strip(), a["type"], a.get("subtype", ""),
            a.get("cf", "operating"), a.get("keywords", ""), int(a.get("active", 1)),
        ),
    )
    conn.commit()


# ---------------------------------------------------------------- 分錄

def _r(x) -> float:
    return round(float(x or 0), 2)


def validate_lines(conn, lines: list[dict]) -> list[dict]:
    clean = []
    codes = {r["code"] for r in conn.execute("SELECT code FROM accounts")}
    for ln in lines:
        d, c = _r(ln.get("debit")), _r(ln.get("credit"))
        if not d and not c:
            continue
        if d < 0 or c < 0:
            raise ValueError("借貸金額不可為負數")
        code = str(ln.get("account_code", "")).strip()
        if code not in codes:
            raise ValueError(f"找不到會計科目：{code}")
        clean.append({"account_code": code, "debit": d, "credit": c, "memo": ln.get("memo", "")})
    if len(clean) < 2:
        raise ValueError("一筆分錄至少需要兩行（借方與貸方）")
    td = round(sum(l["debit"] for l in clean), 2)
    tc = round(sum(l["credit"] for l in clean), 2)
    if td != tc:
        raise ValueError(f"借貸不平衡：借方 {td:,.0f}／貸方 {tc:,.0f}")
    return clean


ENTRY_FIELDS = ["date", "description", "category", "counterparty", "unit_price", "quantity", "status", "note", "source"]


def save_entry(conn, e: dict, entry_id: int | None = None, user: str = "") -> int:
    if not e.get("date"):
        raise ValueError("請輸入日期")
    lines = validate_lines(conn, e.get("lines", []))
    vals = {f: e.get(f) for f in ENTRY_FIELDS}
    for f in ("description", "category", "counterparty", "status", "note"):
        vals[f] = (vals[f] or "").strip()
    vals["source"] = vals["source"] or "manual"
    vals["category"], vals["status"] = split_category_status(
        conn, vals["category"], vals["status"], [l["account_code"] for l in lines])
    for f in ("unit_price", "quantity"):
        vals[f] = float(vals[f]) if vals[f] not in (None, "") else None
    if entry_id:
        conn.execute(
            "UPDATE entries SET " + ",".join(f"{f}=?" for f in ENTRY_FIELDS) +
            ", updated_by=?, updated_at=datetime('now','localtime') WHERE id=?",
            [vals[f] for f in ENTRY_FIELDS] + [user, entry_id],
        )
        conn.execute("DELETE FROM lines WHERE entry_id=?", (entry_id,))
    else:
        cur = conn.execute(
            "INSERT INTO entries(" + ",".join(ENTRY_FIELDS) + ",uid,created_by,updated_by,updated_at) VALUES (" +
            ",".join("?" * len(ENTRY_FIELDS)) + ",lower(hex(randomblob(16))),?,?,datetime('now','localtime'))",
            [vals[f] for f in ENTRY_FIELDS] + [user, user],
        )
        entry_id = cur.lastrowid
    conn.executemany(
        "INSERT INTO lines(entry_id,account_code,debit,credit,memo) VALUES (?,?,?,?,?)",
        [(entry_id, l["account_code"], l["debit"], l["credit"], l["memo"]) for l in lines],
    )
    if "settles" in e:
        _apply_settlement(conn, entry_id, [int(i) for i in e.get("settles") or []])
    conn.commit()
    return entry_id


SETTLED_STATUS = "已核銷"


def _apply_settlement(conn, entry_id: int, ids: list[int]) -> None:
    """把 ids 這幾筆原始款項標成「已核銷」（記錄是被 entry_id 這筆付款沖銷的）；取消勾選的恢復原狀態。"""
    ids = [i for i in ids if i != entry_id]
    for r in conn.execute("SELECT id FROM entries WHERE settled_by=?", (entry_id,)).fetchall():
        if r[0] not in ids:
            conn.execute("UPDATE entries SET status=COALESCE(status_before,status), status_before=NULL, settled_by=NULL WHERE id=?", (r[0],))
    for i in ids:
        conn.execute(
            "UPDATE entries SET status_before=status, status=?, settled_by=? WHERE id=? AND settled_by IS NULL",
            (SETTLED_STATUS, entry_id, i))


def open_items(conn, accounts: list[str], entry_id: int | None = None) -> list[dict]:
    """還沒核銷的款項：在這些負債（或應收）科目上有貸方（應收則借方）、狀態含「未」或「待」的分錄。
    entry_id：正在編輯的付款分錄，它已經核銷的項目也一起列出（打勾）。"""
    if not accounts:
        return []
    acct = {a["code"]: a for a in accounts_list(conn)}
    codes = sorted({c for c in acct for a in accounts if c == a or c.startswith(a + "-")} | set(accounts))
    q = ",".join("?" * len(codes))
    rows = conn.execute(
        f"""SELECT e.id, e.date, e.description, e.counterparty, e.category, e.status, e.settled_by,
                   l.account_code, SUM(l.credit - l.debit) amt
            FROM entries e JOIN lines l ON l.entry_id=e.id
            WHERE l.account_code IN ({q}) AND e.id<>COALESCE(?, -1)
              AND ((e.settled_by IS NULL AND (e.status LIKE '%未%' OR e.status LIKE '%待%')) OR e.settled_by=?)
            GROUP BY e.id, l.account_code ORDER BY e.date, e.id""",
        codes + [entry_id, entry_id or -1]).fetchall()
    out = []
    for r in rows:
        d = dict(r)
        t = acct.get(d["account_code"], {}).get("type")
        d["amount"] = round(d.pop("amt") if t != "asset" else -r["amt"], 2)
        if d["amount"] <= 0:
            continue
        d["account_name"] = acct.get(d["account_code"], {}).get("name", "")
        d["checked"] = bool(entry_id and d["settled_by"] == entry_id)
        out.append(d)
    return out


def delete_entry(conn, entry_id: int) -> None:
    conn.execute("UPDATE bank_tx SET entry_id=NULL WHERE entry_id=?", (entry_id,))
    _apply_settlement(conn, entry_id, [])   # 刪掉付款分錄 → 被它核銷的款項恢復原狀態
    conn.execute("UPDATE entries SET settled_by=NULL WHERE settled_by=?", (entry_id,))
    conn.execute("DELETE FROM entries WHERE id=?", (entry_id,))
    conn.commit()


def list_entries(conn, start: str | None = None, end: str | None = None, q: str = "") -> list[dict]:
    sql = "SELECT * FROM entries WHERE 1=1"
    args: list = []
    if start:
        sql += " AND date>=?"; args.append(start)
    if end:
        sql += " AND date<=?"; args.append(end)
    if q:
        sql += " AND (description LIKE ? OR counterparty LIKE ? OR category LIKE ? OR note LIKE ? OR status LIKE ?)"
        args += [f"%{q}%"] * 5
    sql += " ORDER BY date, id"
    entries = [dict(r) for r in conn.execute(sql, args)]
    if not entries:
        return []
    acct = {a["code"]: a for a in accounts(conn, True)}
    ids = [e["id"] for e in entries]
    by_entry: dict[int, list] = {i: [] for i in ids}
    for chunk in range(0, len(ids), 500):
        part = ids[chunk:chunk + 500]
        for r in conn.execute(
            f"SELECT * FROM lines WHERE entry_id IN ({','.join('?'*len(part))}) ORDER BY id", part
        ):
            d = dict(r)
            d["account_name"] = acct.get(d["account_code"], {}).get("name", "")
            by_entry[d["entry_id"]].append(d)
    for e in entries:
        e["lines"] = by_entry[e["id"]]
        enrich_entry(e, acct)
    return entries


def enrich_entry(e: dict, acct: dict) -> None:
    """推算這筆分錄的『收／支』性質、主要科目與金額，給明細表與匯出用。"""
    lines = e["lines"]
    e["amount"] = round(sum(l["debit"] for l in lines), 2)
    exp = [l for l in lines if acct.get(l["account_code"], {}).get("type") == "expense"]
    rev = [l for l in lines if acct.get(l["account_code"], {}).get("type") == "revenue"]
    if exp and not rev:
        e["kind"] = "支出"
        main = max(exp, key=lambda l: l["debit"] + l["credit"])
        e["report_amount"] = round(sum(l["debit"] - l["credit"] for l in exp), 2)
    elif rev and not exp:
        e["kind"] = "收入"
        main = max(rev, key=lambda l: l["debit"] + l["credit"])
        e["report_amount"] = round(sum(l["credit"] - l["debit"] for l in rev), 2)
    else:
        cash = round(sum(l["debit"] - l["credit"] for l in lines
                         if acct.get(l["account_code"], {}).get("cf") == "cash"), 2)
        if exp or rev:
            e["kind"] = "混合"
        elif cash < 0:
            e["kind"] = "付款"
        elif cash > 0:
            e["kind"] = "收款"
        else:
            e["kind"] = "轉帳"
        noncash = [l for l in lines if acct.get(l["account_code"], {}).get("cf") != "cash"] or lines
        main = max(noncash, key=lambda l: l["debit"] + l["credit"]) if noncash else {"account_code": ""}
        e["report_amount"] = abs(cash) if cash else e["amount"]
    e["main_account"] = main["account_code"]
    e["main_account_name"] = acct.get(main["account_code"], {}).get("name", "")
