"""一鍵匯出 Excel。樣式比照『支出暨應付款項報告』：
深藍標題列、淺藍副標、藍綠表頭、斑馬紋、合計列，金額 #,##0。
"""
from __future__ import annotations

import io

from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

from . import db, reports

NAVY = "17354B"
SUB = "E8EFF4"
HEAD = "286175"
ZEBRA = "F0F5F8"
TOTAL = "DCE9EF"
ALERT = "FCE8D4"
FONT = "Microsoft JhengHei"
NUM = '#,##0;[Red]-#,##0'
NUM_DARK = '#,##0;-#,##0'

thin = Side(style="thin", color="C9D6DF")
BORDER = Border(left=thin, right=thin, top=thin, bottom=thin)


def _fill(c):
    return PatternFill("solid", fgColor=c)


class Sheet:
    def __init__(self, wb, title, widths):
        self.ws = wb.create_sheet(title)
        self.ncol = len(widths)
        for i, w in enumerate(widths, 1):
            self.ws.column_dimensions[get_column_letter(i)].width = w
        self.row = 1
        self.zebra = 0
        self.ws.sheet_view.showGridLines = False

    def _merge_line(self, text, fill, bold, size, color="000000", height=None):
        ws, r = self.ws, self.row
        ws.merge_cells(start_row=r, start_column=1, end_row=r, end_column=self.ncol)
        c = ws.cell(r, 1, text)
        c.font = Font(name=FONT, bold=bold, size=size, color=color)
        c.alignment = Alignment(horizontal="left", vertical="center", indent=1)
        for j in range(1, self.ncol + 1):
            if fill:
                ws.cell(r, j).fill = _fill(fill)
        if height:
            ws.row_dimensions[r].height = height
        self.row += 1

    def title(self, text, subtitle):
        self._merge_line(text, NAVY, True, 16, "FFFFFF", 30)
        self._merge_line(subtitle, SUB, False, 10, "17354B", 20)
        self.row += 1

    def banner(self, text, fill=ALERT, bold=True):
        self._merge_line(text, fill, bold, 11, "000000", 22)

    def note(self, text):
        self._merge_line(text, None, False, 10, "555555")

    def blank(self):
        self.row += 1

    def header(self, cols):
        for j, t in enumerate(cols, 1):
            c = self.ws.cell(self.row, j, t)
            c.font = Font(name=FONT, bold=True, color="FFFFFF")
            c.fill = _fill(HEAD)
            c.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
            c.border = BORDER
        self.ws.row_dimensions[self.row].height = 22
        self.row += 1
        self.zebra = 0
        return self.row

    def data(self, values, num_cols=(), bold=False, fill=None, font_color="000000", indent_first=0):
        r = self.row
        f = fill or (ZEBRA if self.zebra % 2 else None)
        for j, v in enumerate(values, 1):
            c = self.ws.cell(r, j, v)
            c.font = Font(name=FONT, bold=bold, color=font_color)
            c.border = BORDER
            if f:
                c.fill = _fill(f)
            if j in num_cols:
                c.number_format = NUM_DARK if fill == NAVY else NUM
                c.alignment = Alignment(horizontal="right", vertical="center")
            else:
                c.alignment = Alignment(vertical="center", wrap_text=True, indent=indent_first if j == 1 else 0)
        self.zebra += 1
        self.row += 1
        return r

    def total(self, values, num_cols=(), dark=False):
        return self.data(values, num_cols, bold=True, fill=NAVY if dark else TOTAL,
                         font_color="FFFFFF" if dark else "000000")

    def freeze(self, cell):
        self.ws.freeze_panes = cell


def _period_text(start, end):
    if start and end:
        return f"期間 {start.replace('-', '/')} ～ {end.replace('-', '/')}"
    if end:
        return f"截至 {end.replace('-', '/')}"
    if start:
        return f"自 {start.replace('-', '/')} 起"
    return "全部期間"


def build(conn, start: str | None = None, end: str | None = None) -> bytes:
    st = db.get_settings(conn)
    company = st.get("company_name", "")
    unit = st.get("currency", "新臺幣元")
    period = _period_text(start, end)
    ov = reports.overview(conn, start, end)
    entries = db.list_entries(conn, start, end)

    wb = Workbook()
    wb.remove(wb.active)

    # ------------------------------------------------ 款項明細（先建，總覽要用公式引用）
    det = Sheet(wb, "款項明細", [14, 16, 20, 26, 18, 8, 13, 11, 15, 22, 30])
    det.title(f"{company}｜款項逐筆明細", f"{period}　｜　幣別：{unit}")
    det.header(["日期", "款項分類", "列報人／單位", "支出項目", "會計科目", "收支", "單價", "數量／期數", "列報金額", "款項狀態", "憑證／備註"])
    first = det.row
    for e in entries:
        if e["kind"] == "轉帳" and not (e["category"] or e["status"]):
            continue
        qty = e["quantity"] if e["quantity"] else 1
        price = e["unit_price"] if e["unit_price"] else round(e["report_amount"] / qty, 2)
        r = det.data([
            e["date"], e["category"] or "未分類" + e["kind"], e["counterparty"], e["description"],
            e["main_account_name"], e["kind"], price, qty, None, e["status"], e["note"],
        ], num_cols=(7, 8, 9))
        det.ws.cell(r, 9, f"=G{r}*H{r}")
    last = det.row - 1
    det.freeze(f"A{first}")
    det.ws.auto_filter.ref = f"A{first-1}:K{max(last, first)}"
    rng = lambda col: f"'款項明細'!${col}${first}:${col}${max(last, first)}"
    r = det.total(["合計（支出）", None, None, None, None, None, None, None, None, None, None], (9,))
    det.ws.cell(r, 9, f'=SUMIF(F{first}:F{max(last, first)},"支出",I{first}:I{max(last, first)})')
    r = det.total(["合計（收入）", None, None, None, None, None, None, None, None, None, None], (9,))
    det.ws.cell(r, 9, f'=SUMIF(F{first}:F{max(last, first)},"收入",I{first}:I{max(last, first)})')

    # ------------------------------------------------ 財務總覽
    ovs = Sheet(wb, "財務總覽", [28, 20, 58])
    wb.move_sheet(ovs.ws, offset=-1)
    ovs.title(f"{company}｜收支暨應付款項總覽", f"{period}　｜　單位：{unit}")
    ovs.header(["項目", "金額", "說明"])
    ovs.data(["本期收入", ov["total_revenue"], "損益表收入合計"], (2,))
    ovs.data(["本期支出", ov["total_expense"], "損益表成本及費用合計"], (2,))
    ovs.total(["本期損益", ov["net_income"], "收入 − 支出（正數為獲利）"], (2,), dark=True)
    ovs.blank()
    ovs.header(["資金狀況", "金額", "說明"])
    ovs.data(["現金及銀行存款", ov["cash"], "截至期末"], (2,))
    ovs.data(["應收款項", ov["receivable"], "應收帳款＋其他應收款"], (2,))
    ovs.data(["應付款項（流動負債）", ov["payable"], "含應付帳款、應付費用、代墊款、股東往來等"], (2,))
    ovs.blank()
    ovs.header(["款項分類", "列報金額", "狀態／說明"])
    cat_start = ovs.row
    for g in ov["by_category"]:
        r = ovs.data([g["name"], None, f"{g['kind']}｜{g['count']} 筆｜{g['statuses'] or '—'}"], (2,))
        ovs.ws.cell(r, 2, f'=SUMIFS({rng("I")},{rng("B")},A{r},{rng("F")},"{g["kind"]}")')
    if ov["by_category"]:
        r = ovs.total(["累計支出", None, "各分類支出加總"], (2,), dark=True)
        ovs.ws.cell(r, 2, f'=SUMIF({rng("F")},"支出",{rng("I")})')
    ovs.blank()
    ovs.header(["款項狀態", "列報金額", "收支／筆數"])
    for s in ov["by_status"]:
        r = ovs.data([s["name"], None, f"{s['kind']}｜{s['count']} 筆"], (2,))
        ovs.ws.cell(r, 2, f'=SUMIFS({rng("I")},{rng("J")},A{r},{rng("F")},"{s["kind"]}")')
    ovs.blank()
    if ov["monthly"]:
        ovs.header(["月份", "結餘（收入 − 支出）", "收入／支出"])
        for m in ov["monthly"]:
            ovs.data([m["month"], round(m["income"] - m["expense"], 2), f"收入 {m['income']:,.0f}　／　支出 {m['expense']:,.0f}"], (2,))
        ovs.blank()
    pending = [e for e in entries if e["kind"] in ("支出", "收入", "混合") and any(k in (e["status"] or "") for k in ("未", "待"))]
    if pending:
        top = max(pending, key=lambda e: e["report_amount"])
        ovs.banner(f"待處理｜共 {len(pending)} 筆款項狀態未結（最大：{top['counterparty'] or top['description']} {top['report_amount']:,.0f} 元）")
        ovs.note("詳見『待處理事項』分頁。")

    # ------------------------------------------------ 待處理事項
    todo = Sheet(wb, "待處理事項", [12, 22, 26, 15, 22, 40])
    todo.title(f"{company}｜待處理及核對事項", "款項狀態含『未』或『待』之項目")
    todo.header(["日期", "列報人／單位", "支出項目", "金額", "款項狀態", "憑證／備註"])
    for e in pending:
        todo.data([e["date"], e["counterparty"], e["description"], e["report_amount"], e["status"], e["note"]], (4,))
    if not pending:
        todo.note("目前沒有待處理款項。")
    unbooked = conn.execute("SELECT COUNT(*), COALESCE(SUM(amount),0) FROM bank_tx WHERE entry_id IS NULL AND ignored=0").fetchone()
    if unbooked[0]:
        todo.blank()
        todo.banner(f"銀行明細尚有 {unbooked[0]} 筆未建立分錄（淨額 {unbooked[1]:,.0f} 元）")

    # ------------------------------------------------ 日記帳
    jr = Sheet(wb, "日記帳", [8, 12, 30, 10, 22, 14, 14, 24])
    jr.title(f"{company}｜日記帳（借貸分錄）", f"{period}　｜　單位：{unit}")
    jr.header(["傳票號", "日期", "摘要", "科目代號", "會計科目", "借方", "貸方", "對象／備註"])
    td = tc = 0.0
    for i, e in enumerate(entries):
        fill = ZEBRA if i % 2 else None
        for k, l in enumerate(e["lines"]):
            jr.data([
                e["id"] if k == 0 else None, e["date"] if k == 0 else None,
                (e["description"] if k == 0 else l["memo"]) or None,
                l["account_code"], ("　" if l["credit"] else "") + l["account_name"],
                l["debit"] or None, l["credit"] or None,
                (e["counterparty"] if k == 0 else None),
            ], (6, 7), fill=fill or "FFFFFF")
            td += l["debit"]; tc += l["credit"]
    jr.total(["合計", None, None, None, None, round(td, 2), round(tc, 2), "借貸平衡" if round(td - tc, 2) == 0 else "借貸不平衡！"], (6, 7))
    jr.freeze("A5")

    # ------------------------------------------------ 四大報表
    _bs_sheet(wb, conn, company, unit, end)
    _is_sheet(wb, conn, company, unit, start, end, period)
    _cf_sheet(wb, conn, company, unit, start, end, period)
    _eq_sheet(wb, conn, company, unit, start, end, period)

    # ------------------------------------------------ 科目餘額表
    _tb_sheet(wb, conn, company, unit, start, end, period)

    for ws in wb.worksheets:
        ws.page_setup.orientation = "landscape"
        ws.page_setup.fitToWidth = 1
        ws.sheet_properties.pageSetUpPr.fitToPage = True
        ws.page_setup.fitToHeight = 0

    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _groups(sh, groups, label_total):
    for g in groups:
        sh.data([g["name"], None], bold=True, fill=SUB)
        for it in g["items"]:
            sh.data([f"{it['code']}  {it['name']}".strip(), it["amount"]], (2,), indent_first=2)
        sh.data([f"{g['name']}合計", g["total"]], (2,), bold=True)


def _bs_sheet(wb, conn, company, unit, end):
    bs = reports.balance_sheet(conn, end)
    sh = Sheet(wb, "資產負債表", [40, 20])
    sh.title(f"{company}｜資產負債表", f"{_period_text(None, end)}　｜　單位：{unit}")
    sh.header(["資產", "金額"])
    _groups(sh, bs["assets"], "")
    sh.total(["資產總計", bs["total_assets"]], (2,), dark=True)
    sh.blank()
    sh.header(["負債及權益", "金額"])
    _groups(sh, bs["liabilities"], "")
    sh.total(["負債總計", bs["total_liabilities"]], (2,))
    _groups(sh, bs["equity"], "")
    sh.total(["權益總計", bs["total_equity"]], (2,))
    sh.total(["負債及權益總計", round(bs["total_liabilities"] + bs["total_equity"], 2)], (2,), dark=True)
    if not bs["balanced"]:
        sh.banner("注意：資產不等於負債加權益，請檢查分錄。")


def _is_sheet(wb, conn, company, unit, start, end, period):
    inc = reports.income_statement(conn, start, end)
    sh = Sheet(wb, "損益表", [40, 20])
    sh.title(f"{company}｜損益表", f"{period}　｜　單位：{unit}")
    sh.header(["收入", "金額"])
    _groups(sh, inc["revenue"], "")
    sh.total(["收入合計", inc["total_revenue"]], (2,))
    sh.blank()
    sh.header(["成本及費用", "金額"])
    _groups(sh, inc["expense"], "")
    sh.total(["成本及費用合計", inc["total_expense"]], (2,))
    sh.blank()
    sh.data(["營業毛利", inc["gross_profit"]], (2,), bold=True)
    sh.data(["營業淨利（損）", inc["operating_income"]], (2,), bold=True)
    sh.total(["本期淨利（損）", inc["net_income"]], (2,), dark=True)


def _cf_sheet(wb, conn, company, unit, start, end, period):
    cf = reports.cash_flow(conn, start, end)
    sh = Sheet(wb, "現金流量表", [40, 20])
    sh.title(f"{company}｜現金流量表（直接法）", f"{period}　｜　單位：{unit}")
    sh.header(["項目", "金額"])
    for s in cf["sections"]:
        sh.data([s["name"], None], bold=True, fill=SUB)
        for it in s["items"]:
            sh.data([it["name"], it["amount"]], (2,), indent_first=2)
        sh.data([f"{s['name']}淨額", s["total"]], (2,), bold=True)
    sh.total(["本期現金淨增（減）", cf["net_change"]], (2,))
    sh.data(["期初現金及約當現金", cf["begin_cash"]], (2,))
    sh.total(["期末現金及約當現金", cf["end_cash"]], (2,), dark=True)


def _eq_sheet(wb, conn, company, unit, start, end, period):
    eq = reports.equity_statement(conn, start, end)
    cols = eq["columns"]
    sh = Sheet(wb, "權益變動表", [28] + [18] * len(cols) + [18])
    sh.title(f"{company}｜權益變動表", f"{period}　｜　單位：{unit}")
    sh.header(["項目"] + [c["name"] for c in cols] + ["權益合計"])
    nums = tuple(range(2, len(cols) + 3))
    for i, r in enumerate(eq["rows"]):
        vals = [r["name"]] + [r["values"][c["key"]] for c in cols] + [r["total"]]
        if i == len(eq["rows"]) - 1:
            sh.total(vals, nums, dark=True)
        else:
            sh.data(vals, nums)


def _tb_sheet(wb, conn, company, unit, start, end, period, level="detail"):
    tb = reports.trial_balance(conn, start, end, level)
    sh = Sheet(wb, "科目餘額表", [12, 34, 14, 14, 14, 14, 14, 14])
    sh.title(f"{company}｜科目餘額表", f"{period}　｜　單位：{unit}")
    if tb["note"]:
        sh.note(tb["note"])
    r = sh.row
    sh.header(["科目代號", "科目名稱", "期初餘額", "", "本期發生額", "", "期末餘額", ""])
    sh.header(["", "", "借方", "貸方", "借方", "貸方", "借方", "貸方"])
    for j in (1, 2):
        sh.ws.merge_cells(start_row=r, start_column=j, end_row=r + 1, end_column=j)
    for j in (3, 5, 7):
        sh.ws.merge_cells(start_row=r, start_column=j, end_row=r, end_column=j + 1)
    keys = ["open_d", "open_c", "d", "c", "end_d", "end_c"]
    nums = (3, 4, 5, 6, 7, 8)
    z = lambda v: v or None  # noqa: E731
    for g in tb["groups"]:
        sh.data([g["name"], None] + [None] * 6, bold=True, fill=SUB)
        for row in g["rows"]:
            vals = [row["code"], row["name"]] + [z(row[k]) for k in keys]
            if row["kind"] == "parent":
                sh.data(vals, nums, bold=True)
            else:
                sh.data(vals, nums, indent_first=2 if row["kind"] == "child" else 0)
        t = g["total"]
        sh.total(["", t["name"]] + [t[k] for k in keys], nums)
    gr = tb["grand"]
    sh.total(["", "總計"] + [gr[k] for k in keys], nums, dark=True)
    ok = all(tb["balanced"].values())
    sh.note("✓ 期初、本期、期末借貸皆平衡" if ok else "⚠ 借貸不平衡，請檢查分錄")
    sh.freeze("C7" if tb["note"] else "C6")
    return sh


def trial_balance_xlsx(conn, start=None, end=None, level="detail") -> bytes:
    st = db.get_settings(conn)
    wb = Workbook()
    wb.remove(wb.active)
    sh = _tb_sheet(wb, conn, st.get("company_name", ""), st.get("currency", "新臺幣元"), start, end,
                   _period_text(start, end), level)
    sh.ws.page_setup.orientation = "landscape"
    sh.ws.sheet_properties.pageSetUpPr.fitToPage = True
    sh.ws.page_setup.fitToHeight = 0
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()
