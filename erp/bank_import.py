"""銀行明細匯入：讀 CSV / Excel，自動辨識欄位，並推薦對應科目。

支援常見台灣網銀匯出格式：
- 「支出／提款」與「存入／存款」分兩欄，或單一「金額」欄（負數為支出）
- 西元日期（2026/12/03、2026-12-03、20261203）與民國日期（115/12/03、1151203）
- CSV 編碼 UTF-8 或 Big5（cp950）
"""
from __future__ import annotations

import csv
import datetime as _dt
import hashlib
import io
import re

from . import db

HEADER_KEYS = {
    "date": ["交易日期", "日期", "交易日", "帳務日期", "記帳日", "入帳日", "date"],
    "desc": ["摘要", "說明", "交易說明", "備註", "附註", "交易摘要", "對方", "內容", "description", "memo"],
    "withdraw": ["支出", "提款", "支出金額", "提出", "轉出", "扣款", "借方金額", "withdrawal", "debit"],
    "deposit": ["存入", "存款", "存入金額", "收入", "轉入", "貸方金額", "deposit", "credit"],
    "amount": ["金額", "交易金額", "amount"],
    "balance": ["餘額", "結餘", "帳戶餘額", "balance"],
}


def _read_rows(filename: str, data: bytes) -> list[list[str]]:
    name = filename.lower()
    if name.endswith((".xlsx", ".xlsm")):
        import openpyxl

        wb = openpyxl.load_workbook(io.BytesIO(data), data_only=True, read_only=True)
        ws = wb.worksheets[0]
        rows = []
        for r in ws.iter_rows(values_only=True):
            rows.append(["" if v is None else (v.isoformat() if isinstance(v, (_dt.date, _dt.datetime)) else str(v)) for v in r])
        return rows
    if name.endswith(".xls"):
        raise ValueError("舊版 .xls 格式請先在 Excel 另存為 .xlsx 或 CSV 再匯入")
    for enc in ("utf-8-sig", "cp950", "big5hkscs", "utf-16"):
        try:
            text = data.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    else:
        raise ValueError("無法辨識 CSV 編碼，請另存為 UTF-8")
    sample = text[:4096]
    try:
        dialect = csv.Sniffer().sniff(sample, delimiters=",\t;")
    except csv.Error:
        dialect = csv.excel
    return [[c.strip() for c in row] for row in csv.reader(io.StringIO(text), dialect)]


def _match(cell: str, keys: list[str]) -> bool:
    c = cell.replace(" ", "").replace("　", "").lower()
    return any(c == k.lower() or c.startswith(k.lower()) for k in keys)


def detect_columns(rows: list[list[str]]) -> tuple[int, dict]:
    """找出表頭列與各欄位所在位置。"""
    for i, row in enumerate(rows[:30]):
        cols: dict[str, int] = {}
        for j, cell in enumerate(row):
            if not cell:
                continue
            for key, names in HEADER_KEYS.items():
                if key not in cols and _match(cell, names):
                    # 「金額」也會匹配「支出金額」，先比對較明確的
                    cols[key] = j
                    break
        if "date" in cols and ("amount" in cols or "withdraw" in cols or "deposit" in cols):
            return i, cols
    raise ValueError("找不到表頭（需要有『日期』及『金額』或『支出／存入』欄位）")


def parse_date(s: str) -> str | None:
    s = str(s).strip()
    if not s:
        return None
    s = s.split("T")[0].split(" ")[0]
    m = re.match(r"^(\d{2,4})[/\-.年](\d{1,2})[/\-.月](\d{1,2})", s)
    if m:
        y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
    elif re.match(r"^\d{8}$", s):
        y, mo, d = int(s[:4]), int(s[4:6]), int(s[6:])
    elif re.match(r"^\d{7}$", s):  # 民國 1151203
        y, mo, d = int(s[:3]), int(s[3:5]), int(s[5:])
    else:
        return None
    if y < 1911:
        y += 1911
    try:
        return _dt.date(y, mo, d).isoformat()
    except ValueError:
        return None


def parse_num(s) -> float | None:
    if s is None:
        return None
    t = str(s).strip().replace(",", "").replace("$", "").replace("NT", "").replace("元", "")
    if t in ("", "-", "—"):
        return None
    neg = t.startswith("(") and t.endswith(")")
    t = t.strip("()")
    try:
        v = float(t)
    except ValueError:
        return None
    return -v if neg else v


def parse_file(filename: str, data: bytes) -> list[dict]:
    rows = _read_rows(filename, data)
    hi, cols = detect_columns(rows)
    out = []
    for row in rows[hi + 1:]:
        def get(k):
            j = cols.get(k)
            return row[j] if j is not None and j < len(row) else ""
        date = parse_date(get("date"))
        if not date:
            continue
        if "withdraw" in cols or "deposit" in cols:
            w = parse_num(get("withdraw")) or 0
            d = parse_num(get("deposit")) or 0
            amount = round(d - abs(w), 2)
        else:
            amount = parse_num(get("amount")) or 0
        if not amount:
            continue
        out.append({
            "date": date,
            "description": get("desc"),
            "amount": amount,
            "balance": parse_num(get("balance")),
        })
    if not out:
        raise ValueError("檔案中沒有可匯入的交易")
    return out


def import_file(conn, filename: str, data: bytes, bank_account: str) -> dict:
    txs = parse_file(filename, data)
    batch = f"{_dt.datetime.now():%Y%m%d%H%M%S} {filename}"
    added = skipped = 0
    seen: dict[str, int] = {}
    for t in txs:
        base = f"{bank_account}|{t['date']}|{t['description']}|{t['amount']}|{t['balance']}"
        seen[base] = seen.get(base, 0) + 1
        fp = hashlib.sha1(f"{base}|{seen[base]}".encode()).hexdigest()
        try:
            conn.execute(
                "INSERT INTO bank_tx(bank_account,date,description,amount,balance,batch,fingerprint) VALUES (?,?,?,?,?,?,?)",
                (bank_account, t["date"], t["description"], t["amount"], t["balance"], batch, fp),
            )
            added += 1
        except Exception:  # 重複匯入
            skipped += 1
    conn.commit()
    return {"added": added, "skipped": skipped, "batch": batch}


# ---------------------------------------------------------------- 推薦科目

def suggest(conn, description: str, amount: float, bank_account: str = "") -> str | None:
    desc = (description or "").upper()
    # 1) 曾經用相同摘要建立過的分錄 → 沿用
    r = conn.execute(
        """SELECT l.account_code FROM bank_tx b JOIN lines l ON l.entry_id=b.entry_id
           WHERE b.description=? AND l.account_code<>b.bank_account ORDER BY b.id DESC LIMIT 1""",
        (description,),
    ).fetchone()
    if r:
        return r[0]
    # 2) 科目關鍵字
    want = ("expense", "liability", "asset") if amount < 0 else ("revenue", "liability", "equity", "asset")
    best, best_len = None, 0
    for a in db.accounts(conn):
        if a["type"] not in want or a["code"] == bank_account:
            continue
        for kw in filter(None, (k.strip().upper() for k in a["keywords"].split(","))):
            if kw in desc and len(kw) > best_len:
                best, best_len = a["code"], len(kw)
    if best:
        return best
    st = db.get_settings(conn)
    return st.get("acct_expense_default", "6289") if amount < 0 else st.get("acct_income_default", "4111-99")


def list_bank_tx(conn, status: str = "pending") -> list[dict]:
    sql = "SELECT * FROM bank_tx"
    if status == "pending":
        sql += " WHERE entry_id IS NULL AND ignored=0"
    elif status == "done":
        sql += " WHERE entry_id IS NOT NULL"
    elif status == "ignored":
        sql += " WHERE ignored=1"
    sql += " ORDER BY date, id"
    out = []
    for r in conn.execute(sql):
        d = dict(r)
        if d["entry_id"] is None:
            d["suggested"] = suggest(conn, d["description"], d["amount"], d["bank_account"])
        out.append(d)
    return out


def create_entries(conn, items: list[dict]) -> int:
    """items: [{id, account_code, category, counterparty, status, description}]"""
    n = 0
    for it in items:
        t = conn.execute("SELECT * FROM bank_tx WHERE id=?", (it["id"],)).fetchone()
        if not t or t["entry_id"]:
            continue
        amt = abs(t["amount"])
        bank, other = t["bank_account"], it["account_code"]
        if t["amount"] < 0:
            lines = [{"account_code": other, "debit": amt}, {"account_code": bank, "credit": amt}]
            default_status = "已付款"
        else:
            lines = [{"account_code": bank, "debit": amt}, {"account_code": other, "credit": amt}]
            default_status = "已收款"
        eid = db.save_entry(conn, {
            "date": t["date"],
            "description": it.get("description") or t["description"],
            "category": it.get("category", ""),
            "counterparty": it.get("counterparty", ""),
            "status": it.get("status") or default_status,
            "note": "銀行明細匯入",
            "source": "bank",
            "lines": lines,
        })
        conn.execute("UPDATE bank_tx SET entry_id=? WHERE id=?", (eid, t["id"]))
        n += 1
    conn.commit()
    return n
