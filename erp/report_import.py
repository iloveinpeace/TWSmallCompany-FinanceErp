"""匯入既有的『款項明細』Excel（例如支出代墊及未付款報告），轉成借貸分錄。

需要的欄位（表頭名稱）：支出項目、單價＋數量／期數（或列報金額）
選用欄位：日期、款項分類、列報人／單位、款項狀態、憑證／備註、借方科目、貸方科目
若沒有日期欄，會從副標題中的「截至 YYYY/MM/DD」取得，否則用今天。
範本：設定頁「下載範本」，或 erp/templates.py。

有填「借方科目」「貸方科目」就直接用（填代號即可，例如 6212-01）；沒填時自動判斷：
貸方科目：
- 狀態含「已付」          → 預設銀行科目
- 分類或狀態含「代墊」、「核銷」 → 設定的代墊科目（預設 2219 其他應付款－其他）
- 分類含「薪資」           → 設定的應付薪資（預設 2201）
- 其他                     → 設定的應付帳款（預設 2171-99）
借方科目：依支出項目比對費用科目的關鍵字，找不到用設定的預設費用科目（預設 6289 雜費）。
分類或狀態是「收入／已收款／未收款」的列，會改成「借 銀行或應收帳款／貸 收入科目」。
整張表會先全部檢查，有任何一列錯誤就不匯入，並列出錯在哪幾列。
"""
from __future__ import annotations

import datetime as _dt
import io
import re

from . import bank_import, db

COLS = {
    "date": ["日期"],
    "category": ["款項分類", "分類"],
    "counterparty": ["列報人／單位", "列報人", "對象", "廠商"],
    "description": ["支出項目", "支出項目／摘要", "項目", "摘要"],
    "unit_price": ["單價"],
    "quantity": ["數量／期數", "數量"],
    "amount": ["列報金額", "金額"],
    "status": ["款項狀態", "狀態"],
    "note": ["憑證／備註", "備註"],
    "debit": ["借方科目", "借方科目代號", "借方"],
    "credit": ["貸方科目", "貸方科目代號", "貸方"],
}


def _code(v) -> str:
    """「6212-01 文具用品」或 6212（數字）都取出代號。"""
    if v is None:
        return ""
    if isinstance(v, float) and v.is_integer():
        v = int(v)
    s = str(v).strip()
    return s.split()[0] if s else ""


def _expense_account(conn, text: str, default: str) -> str:
    t = (text or "").upper()
    best, best_len = default, 0
    for a in db.accounts(conn):
        if a["type"] != "expense":
            continue
        for kw in filter(None, (k.strip().upper() for k in a["keywords"].split(","))):
            if kw in t and len(kw) > best_len:
                best, best_len = a["code"], len(kw)
    return best


def _credit_account(category: str, status: str, bank: str, st: dict) -> str:
    s = f"{category}|{status}"
    if "已付" in status:
        return bank
    if "代墊" in s or "核銷" in s:
        return st.get("acct_advance", "2219")
    if "薪資" in category:
        return st.get("acct_salary_payable", "2201")
    return st.get("acct_ap", "2171-99")


def _is_income(category: str, status: str) -> bool:
    return "收入" in category or status in ("已收款", "未收款")


def import_report(conn, filename: str, data: bytes) -> dict:
    import openpyxl

    wb = openpyxl.load_workbook(io.BytesIO(data), data_only=True)
    st = db.get_settings(conn)
    bank = st.get("default_bank_account", "1103-01")
    codes = {a["code"] for a in db.accounts(conn, True)}
    for ws in wb.worksheets:
        rows = [list(r) for r in ws.iter_rows(values_only=True)]
        for hi, row in enumerate(rows[:20]):
            names = [str(c).strip() if c is not None else "" for c in row]
            idx = {}
            for key, opts in COLS.items():
                for j, n in enumerate(names):
                    if n in opts:
                        idx[key] = j
                        break
            if "description" in idx and ("amount" in idx or "unit_price" in idx):
                break
        else:
            continue
        default_date = _dt.date.today().isoformat()
        for r in rows[:hi]:
            for c in r:
                m = re.search(r"(\d{4})[/\-.](\d{1,2})[/\-.](\d{1,2})", str(c or ""))
                if m:
                    default_date = _dt.date(*map(int, m.groups())).isoformat()
                    break
        todo, errors = [], []
        for n, r in enumerate(rows[hi + 1:], start=hi + 2):
            def get(k):
                j = idx.get(k)
                return r[j] if j is not None and j < len(r) else None
            desc = str(get("description") or "").strip()
            price, qty = bank_import.parse_num(get("unit_price")), bank_import.parse_num(get("quantity")) or 1
            amount = bank_import.parse_num(get("amount"))
            if not amount and price:
                amount = round(price * qty, 2)
            if not desc or not amount or desc.startswith(("合計", "小計", "總計")):
                continue   # 合計列、空白列
            if amount < 0:
                errors.append(f"第 {n} 列：金額不可為負數")
                continue
            cat = str(get("category") or "").strip()
            status = str(get("status") or "").strip()
            d = get("date")
            date = d.date().isoformat() if isinstance(d, _dt.datetime) else (
                d.isoformat() if isinstance(d, _dt.date) else (bank_import.parse_date(str(d)) if d else None)) or default_date
            debit, credit = _code(get("debit")), _code(get("credit"))
            if _is_income(cat, status):
                debit = debit or (bank if status != "未收款" else "1172-99")
                credit = credit or st.get("acct_income_default", "4111-99")
            else:
                debit = debit or _expense_account(conn, desc, st.get("acct_expense_default", "6289"))
                credit = credit or _credit_account(cat, status, bank, st)
            bad = [c for c in (debit, credit) if c not in codes]
            if bad:
                errors.append(f"第 {n} 列：找不到科目代號 {'、'.join(bad)}")
                continue
            todo.append({
                "date": date, "description": desc, "category": cat,
                "counterparty": str(get("counterparty") or "").strip(),
                "unit_price": price, "quantity": qty if price else None,
                "status": status, "note": str(get("note") or "").strip(),
                "source": "report",
                "lines": [{"account_code": debit, "debit": amount}, {"account_code": credit, "credit": amount}],
            })
        if errors:
            raise ValueError("沒有匯入任何資料，請修正後再匯入：\n" + "\n".join(errors[:30]))
        for e in todo:
            db.save_entry(conn, e)
        created = len(todo)
        return {"created": created, "sheet": ws.title, "date": default_date}
    raise ValueError("找不到含『支出項目』與『單價／列報金額』欄位的工作表")
