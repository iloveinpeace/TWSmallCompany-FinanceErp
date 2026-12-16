"""會計科目表：內建範本（依《商業會計項目表》）、Excel／CSV 匯入、舊科目轉換。

內建範本在 erp/charts/：
- basic.csv  精簡版（約 200 個，一般小公司常用）
- full.csv   完整版（商業會計項目表全部 4 碼科目＋常用子目）

科目代號規則（常見會計軟體的格式都可以直接匯入）：
- 4 碼為「科目」，例如 1103 銀行存款
- 4 碼 + 「-」+ 子目，例如 1103-01 銀行存款-主要往來帳戶；子目的上層科目就是前 4 碼
類別、子分類、現金流量分類都依代號自動判斷，匯入後可以在「會計科目」頁個別修改。
"""
from __future__ import annotations

import csv
import io
import os
import shutil
import datetime as _dt

CHART_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "charts")
CHARTS = {"basic": "精簡版（一般小公司常用，約 200 個科目）", "full": "完整版（商業會計項目表全部科目）"}


def parent_of(code: str) -> str:
    return code.split("-")[0] if "-" in code else ""


def classify(code: str, name: str = "") -> tuple[str, str, str]:
    """依代號回傳 (type, subtype, cf)。"""
    base = code.split("-")[0].upper()
    d1, d2 = base[:1], base[:2]
    n2 = int(d2) if d2.isdigit() else 0
    if d1 == "1":
        if base[:3] in ("110",) and base[:4] in ("1101", "1102", "1103", "1104", "1105", "1106", "1107"):
            return "asset", "流動資產", "cash"
        if n2 <= 14:
            return "asset", "流動資產", "operating"
        if "累計折舊" in name or "累計攤銷" in name:
            return "asset", "非流動資產", "operating"
        return "asset", "非流動資產", "investing"
    if d1 == "2":
        if n2 <= 23:
            fin = base[:3] in ("210", "211") or base in ("2322", "2321", "2655", "2220")
            return "liability", "流動負債", "financing" if fin else "operating"
        fin = base[:3] in ("253", "254", "261", "262") or base in ("2645", "2655")
        return "liability", "非流動負債", "financing" if fin else "operating"
    if d1 == "3":
        sub = {"31": "股本", "32": "資本公積", "33": "保留盈餘", "34": "其他權益", "35": "庫藏股票", "36": "非控制權益"}.get(d2, "其他權益")
        return "equity", sub, "financing"
    if d1 == "4":
        return "revenue", "營業收入", "operating"
    if d1 == "5":
        return "expense", "營業成本", "operating"
    if d1 == "6":
        if base[:3] in ("651", "652"):
            return "revenue", "其他收益及費損淨額", "operating"
        if base[:3] in ("655", "656"):
            return "expense", "其他收益及費損淨額", "operating"
        return "expense", "營業費用", "operating"
    if d1 == "7":
        if base[:3] == "795":
            return "expense", "所得稅", "operating"
        if n2 <= 74:
            return "revenue", "營業外收入及利益", "operating"
        return "expense", "營業外費用及損失", "operating"
    if d1 == "8":
        return "revenue", "其他綜合損益", "operating"
    return "expense", "其他", "operating"


# 常用明細科目的「銀行摘要關鍵字」（銀行明細匯入、款項明細匯入時用來推薦科目）
KEYWORDS = {
    "1102-01": "零用金,ATM,提款,提領",
    "6210-01": "薪資,薪水",
    "6210-03": "獎金",
    "6211": "租金,房租",
    "6212-01": "文具",
    "6212-02": "印刷",
    "6212-05": "碳粉,墨水",
    "6213-01": "高鐵,台鐵,計程車,UBER,捷運,客運",
    "6213-02": "住宿,飯店,旅館",
    "6213-03": "加油,油資,中油",
    "6213-05": "ETC,遠通",
    "6214": "運費,搬運,物流,宅配,黑貓,新竹貨運",
    "6215-01": "中華電信,電話,電信",
    "6215-02": "網路,寬頻,HINET",
    "6215-03": "郵資,郵票,掛號",
    "6215-04": "匯費",
    "6216-01": "修繕,維修",
    "6217": "廣告,FACEBOOK,GOOGLE,META,LINE廣告",
    "6218-01": "水費,自來水",
    "6218-02": "電費,台電",
    "6218-03": "瓦斯",
    "6219-01": "勞保",
    "6219-02": "健保",
    "6220": "交際,餐敘,禮品",
    "6222-01": "營業稅",
    "6222-02": "印花",
    "6222-03": "牌照稅",
    "6227": "伙食,便當,誤餐",
    "6235": "手續費,跨行",
    "6239": "會計師,律師,記帳",
    "6240": "勞報,勞務報酬",
    "6288-02": "書報,雜誌",
    "6288-04": "規費",
    "6288-06": "停車",
    "6288-07": "招待",
    "7101": "利息",
    "7510-02": "利息支出",
    "2335-04": "代扣",
}

# 舊版內建 46 個簡化科目 → 新科目表的對照（自動轉換既有分錄用）
OLD_TO_NEW = {
    "1100": "1101", "1110": "1103-01", "1150": "1172-99", "1170": "1206", "1200": "1301",
    "1260": "1429", "1280": "1471", "1500": "1691", "1590": "1693", "1800": "1920",
    "2150": "2171-99", "2170": "2209", "2180": "2201", "2190": "2219", "2280": "2335",
    "2300": "2655", "2500": "2541",
    "3110": "3110", "3200": "3211", "3350": "3351",
    "4100": "4111-99", "4110": "4170", "4800": "7101", "4900": "7190",
    "5100": "5111",
    "6110": "6210-01", "6120": "6211", "6125": "6244", "6130": "6212-01", "6140": "6213-01",
    "6150": "6214", "6160": "6215-01", "6170": "6216-01", "6180": "6217", "6190": "6218-02",
    "6200": "6219-01", "6210": "6220", "6220": "6222", "6230": "6239", "6240": "6227",
    "6250": "6224", "6260": "6235", "6290": "6289",
    "7100": "7510", "7900": "7590", "8100": "7951",
}

# 換新科目表後，設定裡預設要用的科目
NEW_SETTINGS = {
    "default_bank_account": "1103-01",
    "acct_expense_default": "6289",
    "acct_income_default": "4111-99",
    "acct_ap": "2171-99",
    "acct_advance": "2219",
    "acct_salary_payable": "2201",
    "acct_retained": "3351",
}


def read_chart_rows(filename: str, data: bytes) -> list[tuple[str, str]]:
    """讀取科目表檔案（.xlsx 或 .csv）：找到「科目代號」「科目名稱」兩欄。"""
    rows: list[list] = []
    if filename.lower().endswith((".xlsx", ".xlsm")):
        import openpyxl
        wb = openpyxl.load_workbook(io.BytesIO(data), data_only=True, read_only=True)
        best: list[list] = []
        for ws in wb.worksheets:   # 取科目最多的那張工作表
            sheet = [list(r) for r in ws.iter_rows(values_only=True)]
            n = sum(1 for r in sheet if r and r[0] is not None and str(r[0]).strip()[:1].isdigit())
            if n > sum(1 for r in best if r and r[0] is not None and str(r[0]).strip()[:1].isdigit()):
                best = sheet
        rows = best
    else:
        for enc in ("utf-8-sig", "cp950", "big5"):
            try:
                text = data.decode(enc)
                break
            except UnicodeDecodeError:
                continue
        else:
            raise ValueError("無法辨識檔案編碼")
        rows = list(csv.reader(io.StringIO(text)))
    ci, ni, start = 0, 1, 0
    for i, r in enumerate(rows[:30]):
        names = [str(c or "").strip() for c in r]
        if any("代號" in n or "編號" in n for n in names) and any("名稱" in n for n in names):
            ci = next(j for j, n in enumerate(names) if "代號" in n or "編號" in n)
            ni = next(j for j, n in enumerate(names) if "名稱" in n)
            start = i + 1
            break
    out, seen = [], set()
    for r in rows[start:]:
        if len(r) <= max(ci, ni):
            continue
        code, name = str(r[ci] or "").strip(), str(r[ni] or "").strip()
        if not code or not name or not code[0].isdigit() or code in seen:
            continue
        seen.add(code)
        out.append((code, name))
    if not out:
        raise ValueError("檔案裡找不到「科目代號／科目名稱」資料")
    return out


def builtin_chart(kind: str = "basic") -> list[tuple[str, str]]:
    if kind not in CHARTS:
        raise ValueError(f"沒有這個科目表範本：{kind}")
    with open(os.path.join(CHART_DIR, f"{kind}.csv"), "rb") as f:
        return read_chart_rows(f"{kind}.csv", f.read())


def is_old_default_chart(conn) -> bool:
    codes = {r[0] for r in conn.execute("SELECT code FROM accounts")}
    return "1110" in codes and "6290" in codes and "1103" not in codes


def backup_db(db_path: str, tag: str) -> str | None:
    if not os.path.exists(db_path):
        return None
    folder = os.path.join(os.path.dirname(db_path), "backups")
    os.makedirs(folder, exist_ok=True)
    dst = os.path.join(folder, f"erp_{_dt.datetime.now():%Y%m%d_%H%M%S}_{tag}.db")
    shutil.copy2(db_path, dst)
    return dst


def apply_chart(conn, rows: list[tuple[str, str]], migrate_old: bool = False, deactivate_missing: bool = False) -> dict:
    """把科目表寫進資料庫。

    - 新科目：新增，類別自動判斷
    - 已有的科目：更新名稱（保留你改過的類別、關鍵字）
    - migrate_old：把舊版內建科目的分錄轉到新科目（OLD_TO_NEW），並刪掉舊科目
    - deactivate_missing：表裡沒有、也沒被分錄用到的科目改成停用
    """
    existing = {r["code"]: dict(r) for r in conn.execute("SELECT * FROM accounts")}
    new_codes = {c for c, _ in rows}
    added = updated = 0
    with conn:
        old_kw = {}
        if migrate_old:
            # 舊科目的關鍵字搬到對應的新科目
            for old, new in OLD_TO_NEW.items():
                if old in existing and existing[old]["keywords"]:
                    old_kw[new] = existing[old]["keywords"]
        for code, name in rows:
            t, sub, cf = classify(code, name)
            kw = KEYWORDS.get(code) or old_kw.get(code, "")
            if code in existing and not (migrate_old and code in OLD_TO_NEW):
                conn.execute("UPDATE accounts SET name=? WHERE code=?", (name, code))
                if kw and not existing[code]["keywords"]:
                    conn.execute("UPDATE accounts SET keywords=? WHERE code=?", (kw, code))
                updated += 1
            else:
                conn.execute(
                    """INSERT INTO accounts(code,name,type,subtype,cf,keywords,active) VALUES (?,?,?,?,?,?,1)
                       ON CONFLICT(code) DO UPDATE SET name=excluded.name,type=excluded.type,subtype=excluded.subtype,
                       cf=excluded.cf,keywords=excluded.keywords,active=1""",
                    (code, name, t, sub, cf, kw),
                )
                added += code not in existing
                updated += code in existing
        moved = 0
        if migrate_old:
            mp = {o: n for o, n in OLD_TO_NEW.items() if n in new_codes}
            conn.execute("CREATE TEMP TABLE IF NOT EXISTS _map(old TEXT PRIMARY KEY, new TEXT)")
            conn.execute("DELETE FROM _map")
            conn.executemany("INSERT INTO _map VALUES (?,?)", list(mp.items()))
            moved = conn.execute(
                "UPDATE lines SET account_code=(SELECT new FROM _map WHERE old=lines.account_code) "
                "WHERE account_code IN (SELECT old FROM _map)").rowcount
            conn.execute(
                "UPDATE bank_tx SET bank_account=(SELECT new FROM _map WHERE old=bank_tx.bank_account) "
                "WHERE bank_account IN (SELECT old FROM _map)")
            for o in mp:
                if o not in new_codes:
                    conn.execute("DELETE FROM accounts WHERE code=?", (o,))
            for k, v in NEW_SETTINGS.items():
                conn.execute("INSERT OR REPLACE INTO settings(key,value) VALUES (?,?)", (k, v))
            conn.execute("DROP TABLE _map")
        deactivated = 0
        if deactivate_missing:
            used = {r[0] for r in conn.execute("SELECT DISTINCT account_code FROM lines")}
            for code in existing:
                if code not in new_codes and code not in used:
                    deactivated += conn.execute("UPDATE accounts SET active=0 WHERE code=? AND active=1", (code,)).rowcount
    return {"added": added, "updated": updated, "moved_lines": moved, "deactivated": deactivated, "total": len(rows)}
