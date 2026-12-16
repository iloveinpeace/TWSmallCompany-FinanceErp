"""下載用 Excel 範本：匯入既有款項明細。"""
from __future__ import annotations

import io

from openpyxl import Workbook
from openpyxl.comments import Comment
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.worksheet.datavalidation import DataValidation

from . import db

FONT = "Microsoft JhengHei"
NAVY, HEAD, SUB, YELLOW = "17354B", "286175", "E8EFF4", "FFF8DC"
thin = Side(style="thin", color="C9D6DF")
BORDER = Border(left=thin, right=thin, top=thin, bottom=thin)

COLUMNS = [
    # 表頭, 寬度, 說明, 是否必填
    ("日期", 12, "西元或民國年都可以，例如 2026/12/3、115/12/03。留空會用今天。", False),
    ("款項分類", 12, "下拉選單，可自行輸入。填「收入」會記成收入。", False),
    ("列報人／單位", 16, "付款對象或代墊人，例如：中華電信、王小明。", False),
    ("支出項目／摘要", 28, "必填。這筆款項的內容。", True),
    ("單價", 11, "單價 × 數量 ＝ 金額。只想填總金額就留空，改填「列報金額」。", False),
    ("數量／期數", 9, "留空視為 1。", False),
    ("列報金額", 12, "單價和數量都有填時可以留空，系統會自己算。", False),
    ("款項狀態", 16, "下拉選單：已付款／未付款／已代墊…，會影響貸方科目。", False),
    ("憑證／備註", 22, "發票號碼、收據編號等。", False),
    ("借方科目", 11, "選填，填科目代號（例如 6212-01）。留空由系統依「支出項目」判斷。", False),
    ("借方科目名稱", 22, "自動帶出，不用填。", False),
    ("貸方科目", 11, "選填，填科目代號（例如 1103-01、2171-99）。留空由系統依「款項狀態」判斷。", False),
    ("貸方科目名稱", 22, "自動帶出，不用填。", False),
]

SAMPLES = [
    ("2026/12/01", "一般支出", "中華電信", "11 月電話費", 1399, 1, None, "已付款", "發票 AB12345678", "6215-01", "1103-01"),
    ("2026/12/02", "代墊", "王小明", "高鐵 出差來回", 2980, 1, None, "已代墊／返還待確認", "車票收據", None, None),
    ("2026/12/05", "一般支出", "某某印刷行", "展覽 DM 印製", 3.5, 2000, None, "未付款", "估價單 #1205", "6212-02", "2171-99"),
    ("2026/12/10", "薪資", "全體員工", "12 月薪資", None, None, 185000, "未付款", "", "6210-01", "2201"),
    ("2026/12/15", "收入", "某某客戶", "顧問服務費", None, None, 50000, "已收款", "發票 CD87654321", "1103-01", "4611"),
]


def report_import_template(conn) -> bytes:
    st = db.get_settings(conn)
    accts = [a for a in db.accounts(conn) if a["active"]]
    wb = Workbook()
    ws = wb.active
    ws.title = "款項明細"
    n = len(COLUMNS)
    ws.sheet_view.showGridLines = False

    def line(r, text, fill, color, size, bold, h):
        ws.merge_cells(start_row=r, start_column=1, end_row=r, end_column=n)
        c = ws.cell(r, 1, text)
        c.font = Font(name=FONT, bold=bold, size=size, color=color)
        c.alignment = Alignment(vertical="center", wrap_text=True, indent=1)
        for j in range(1, n + 1):
            ws.cell(r, j).fill = PatternFill("solid", fgColor=fill)
        ws.row_dimensions[r].height = h

    line(1, f"{st.get('company_name', '')}｜款項明細匯入範本", NAVY, "FFFFFF", 16, True, 30)
    line(2, "用法：從第 5 列開始一列填一筆（範例列可以直接刪掉或覆蓋）。黃色欄位必填。"
            "填好後到「設定 → 匯入既有的款項明細 Excel」選這個檔案。整張表會先檢查，有錯誤會列出列號，全部正確才會匯入。",
         SUB, "17354B", 10, False, 36)
    hr = 4
    for j, (h, w, tip, req) in enumerate(COLUMNS, 1):
        c = ws.cell(hr, j, h)
        c.font = Font(name=FONT, bold=True, color="FFFFFF")
        c.fill = PatternFill("solid", fgColor="B8860B" if req else HEAD)
        c.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
        c.border = BORDER
        c.comment = Comment(tip, "ERP")
        ws.column_dimensions[c.column_letter].width = w
    ws.row_dimensions[hr].height = 24
    ws.freeze_panes = "A5"

    first, last = hr + 1, hr + 500
    for i in range(first, last + 1):
        sample = SAMPLES[i - first] if i - first < len(SAMPLES) else None
        vals = list(sample) if sample else [None] * 11
        # 欄位順序：日期..憑證(9 欄)、借方(10)、借方名稱(11)、貸方(12)、貸方名稱(13)
        row = vals[:9] + [vals[9], f'=IF(J{i}="","",IFERROR(VLOOKUP(""&J{i},科目表!$A:$B,2,FALSE),"⚠ 查無此科目"))',
                          vals[10], f'=IF(L{i}="","",IFERROR(VLOOKUP(""&L{i},科目表!$A:$B,2,FALSE),"⚠ 查無此科目"))']
        for j, v in enumerate(row, 1):
            c = ws.cell(i, j, v)
            c.font = Font(name=FONT, color="7F7F7F" if j in (11, 13) else "000000")
            c.border = BORDER
            if j == 4:
                c.fill = PatternFill("solid", fgColor=YELLOW)
            if j in (5, 7):
                c.number_format = "#,##0.##"
            if j in (10, 12):
                c.number_format = "@"
    for i in range(first, first + len(SAMPLES)):
        for j in (10, 12):
            v = ws.cell(i, j).value
            if v is not None:
                ws.cell(i, j).value = str(v)

    cats = [s.strip() for s in st.get("categories", "").split(",") if s.strip()]
    stats = [s.strip() for s in st.get("statuses", "").split(",") if s.strip()]
    lists = wb.create_sheet("選項")
    for i, v in enumerate(cats, 1):
        lists.cell(i, 1, v)
    for i, v in enumerate(stats, 1):
        lists.cell(i, 2, v)
    lists.sheet_state = "hidden"
    for col, ref, cnt in (("B", "A", len(cats)), ("H", "B", len(stats))):
        if cnt:
            dv = DataValidation(type="list", formula1=f"=選項!${ref}$1:${ref}${cnt}", allow_blank=True, showErrorMessage=False)
            ws.add_data_validation(dv)
            dv.add(f"{col}{first}:{col}{last}")
    dv = DataValidation(type="list", formula1=f"=科目表!$A$2:$A${len(accts) + 1}", allow_blank=True,
                        showErrorMessage=True, errorTitle="科目代號", error="請輸入「科目表」工作表裡有的代號")
    ws.add_data_validation(dv)
    dv.add(f"J{first}:J{last}")
    dv.add(f"L{first}:L{last}")

    ca = wb.create_sheet("科目表")
    ca.sheet_view.showGridLines = False
    for j, (h, w) in enumerate((("科目代號", 12), ("科目名稱", 40), ("類別", 8)), 1):
        c = ca.cell(1, j, h)
        c.font = Font(name=FONT, bold=True, color="FFFFFF")
        c.fill = PatternFill("solid", fgColor=HEAD)
        ca.column_dimensions[c.column_letter].width = w
    tname = {"asset": "資產", "liability": "負債", "equity": "權益", "revenue": "收入", "expense": "費用"}
    for i, a in enumerate(accts, 2):
        ca.cell(i, 1, a["code"]).number_format = "@"
        ca.cell(i, 2, a["name"])
        ca.cell(i, 3, tname.get(a["type"], ""))
    ca.freeze_panes = "A2"

    guide = wb.create_sheet("填寫說明")
    guide.column_dimensions["A"].width = 16
    guide.column_dimensions["B"].width = 90
    rows = [("欄位", "說明")] + [(h, tip + ("（必填）" if req else "")) for h, _, tip, req in COLUMNS] + [
        ("", ""),
        ("沒填科目時", "借方：依「支出項目」比對科目關鍵字，找不到就用預設費用科目 "
                     f"{st.get('acct_expense_default', '6289')}。"),
        ("", f"貸方：狀態含「已付」→ 預設銀行 {st.get('default_bank_account', '')}；分類或狀態含「代墊／核銷」→ "
             f"{st.get('acct_advance', '2219')}；分類含「薪資」→ {st.get('acct_salary_payable', '2201')}；"
             f"其他 → 應付帳款 {st.get('acct_ap', '2171-99')}。"),
        ("", f"收入：分類填「收入」或狀態為已收款／未收款 → 借 銀行（未收款則借 1172-99 應收帳款）、"
             f"貸 {st.get('acct_income_default', '4111-99')}。"),
        ("合計列", "「支出項目」以合計／小計／總計開頭的列，以及沒有金額的列，會自動略過。"),
        ("匯入後", "到「日記帳」可以逐筆檢查、修改或刪除。"),
    ]
    for i, (a, b) in enumerate(rows, 1):
        guide.cell(i, 1, a).font = Font(name=FONT, bold=(i == 1 or bool(a)))
        c = guide.cell(i, 2, b)
        c.font = Font(name=FONT, bold=(i == 1))
        c.alignment = Alignment(wrap_text=True, vertical="top")
    wb.move_sheet("填寫說明", offset=-2)

    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()
