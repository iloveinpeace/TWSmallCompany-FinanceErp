"""四大報表：資產負債表、損益表、現金流量表、權益變動表。

所有報表都直接從分錄明細（lines）即時計算，沒有另外的結帳步驟：
- 本期損益 = 收入 − 費用
- 資產負債表上的「本期損益／累積盈虧」= 保留盈餘科目餘額 + 截至該日的所有損益
"""
from __future__ import annotations

import datetime as _dt

from . import db



def _retained(conn) -> str:
    return db.get_settings(conn).get("acct_retained") or "3351"


def _prev_day(d: str) -> str:
    return (_dt.date.fromisoformat(d) - _dt.timedelta(days=1)).isoformat()


def balances(conn, start: str | None = None, end: str | None = None) -> dict[str, dict]:
    """各科目在期間內的借方合計、貸方合計。"""
    sql = (
        "SELECT l.account_code code, SUM(l.debit) d, SUM(l.credit) c FROM lines l "
        "JOIN entries e ON e.id=l.entry_id WHERE 1=1"
    )
    args: list = []
    if start:
        sql += " AND e.date>=?"; args.append(start)
    if end:
        sql += " AND e.date<=?"; args.append(end)
    sql += " GROUP BY l.account_code"
    return {r["code"]: {"d": r["d"] or 0, "c": r["c"] or 0} for r in conn.execute(sql, args)}


def _natural(acct_type: str, d: float, c: float) -> float:
    """依科目性質回傳正常餘額（資產、費用為借餘；其餘為貸餘）。"""
    return round(d - c, 2) if acct_type in ("asset", "expense") else round(c - d, 2)


def _group(rows: list[dict]) -> list[dict]:
    groups: dict[str, dict] = {}
    for r in rows:
        g = groups.setdefault(r["subtype"] or "其他", {"name": r["subtype"] or "其他", "items": [], "total": 0.0})
        g["items"].append(r)
        g["total"] = round(g["total"] + r["amount"], 2)
    return list(groups.values())


def income_statement(conn, start: str | None, end: str | None) -> dict:
    accts = db.accounts(conn, True)
    bal = balances(conn, start, end)
    rev, exp = [], []
    for a in accts:
        if a["type"] not in ("revenue", "expense") or a["code"] not in bal:
            continue
        b = bal[a["code"]]
        amt = _natural(a["type"], b["d"], b["c"])
        if not amt:
            continue
        row = {"code": a["code"], "name": a["name"], "subtype": a["subtype"], "amount": amt}
        (rev if a["type"] == "revenue" else exp).append(row)
    total_rev = round(sum(r["amount"] for r in rev), 2)
    total_exp = round(sum(r["amount"] for r in exp), 2)
    op_rev = sum(r["amount"] for r in rev if r["subtype"] == "營業收入")
    cogs = sum(r["amount"] for r in exp if r["subtype"] == "營業成本")
    opex = sum(r["amount"] for r in exp if r["subtype"] == "營業費用")
    return {
        "title": "損益表",
        "start": start, "end": end,
        "revenue": _group(rev), "expense": _group(exp),
        "total_revenue": total_rev, "total_expense": total_exp,
        "gross_profit": round(op_rev - cogs, 2),
        "operating_income": round(op_rev - cogs - opex, 2),
        "net_income": round(total_rev - total_exp, 2),
    }


def net_income(conn, start: str | None, end: str | None) -> float:
    return income_statement(conn, start, end)["net_income"]


def balance_sheet(conn, as_of: str | None) -> dict:
    accts = db.accounts(conn, True)
    bal = balances(conn, None, as_of)
    out = {"asset": [], "liability": [], "equity": []}
    for a in accts:
        if a["type"] not in out or a["code"] not in bal:
            continue
        b = bal[a["code"]]
        amt = _natural(a["type"], b["d"], b["c"])
        if not amt:
            continue
        out[a["type"]].append({"code": a["code"], "name": a["name"], "subtype": a["subtype"], "amount": amt})
    ni = net_income(conn, None, as_of)
    if ni:
        out["equity"].append({"code": "", "name": "累積本期損益（未結轉）", "subtype": "保留盈餘", "amount": ni})
    ta = round(sum(r["amount"] for r in out["asset"]), 2)
    tl = round(sum(r["amount"] for r in out["liability"]), 2)
    te = round(sum(r["amount"] for r in out["equity"]), 2)
    return {
        "title": "資產負債表",
        "as_of": as_of,
        "assets": _group(out["asset"]), "liabilities": _group(out["liability"]), "equity": _group(out["equity"]),
        "total_assets": ta, "total_liabilities": tl, "total_equity": te,
        "balanced": round(ta - tl - te, 2) == 0,
    }


CF_LABEL = {"operating": "營業活動", "investing": "投資活動", "financing": "籌資活動"}


def cash_flow(conn, start: str | None, end: str | None) -> dict:
    """直接法：找出每筆動到現金科目的分錄，按對方科目的現金流量分類歸類。"""
    accts = {a["code"]: a for a in db.accounts(conn, True)}
    cash_codes = {c for c, a in accts.items() if a["cf"] == "cash"}

    def cash_balance(until: str | None) -> float:
        if until is None:
            return 0.0
        b = balances(conn, None, until)
        return round(sum(b[c]["d"] - b[c]["c"] for c in cash_codes if c in b), 2)

    sql = "SELECT e.id, l.account_code code, l.debit d, l.credit c FROM lines l JOIN entries e ON e.id=l.entry_id WHERE 1=1"
    args: list = []
    if start:
        sql += " AND e.date>=?"; args.append(start)
    if end:
        sql += " AND e.date<=?"; args.append(end)
    by_entry: dict[int, list] = {}
    for r in conn.execute(sql, args):
        by_entry.setdefault(r["id"], []).append(r)

    sections = {k: {} for k in CF_LABEL}
    for rows in by_entry.values():
        if not any(r["code"] in cash_codes for r in rows):
            continue
        for r in rows:
            if r["code"] in cash_codes:
                continue
            a = accts.get(r["code"], {"cf": "operating", "name": r["code"], "type": ""})
            cf = a["cf"] if a["cf"] in sections else "operating"
            amt = (r["c"] or 0) - (r["d"] or 0)   # 對方科目貸方＝現金流入
            label = ("收現－" if amt > 0 else "付現－") + a["name"]
            if a["type"] in ("revenue",):
                label = "收現－" + a["name"]
            elif a["type"] == "expense":
                label = "付現－" + a["name"]
            sections[cf][label] = round(sections[cf].get(label, 0) + amt, 2)

    out = []
    total = 0.0
    for k, label in CF_LABEL.items():
        items = [{"name": n, "amount": v} for n, v in sorted(sections[k].items(), key=lambda x: -x[1]) if v]
        sub = round(sum(i["amount"] for i in items), 2)
        total += sub
        out.append({"key": k, "name": label + "之現金流量", "items": items, "total": sub})
    begin = cash_balance(_prev_day(start)) if start else 0.0
    end_bal = cash_balance(end) if end else cash_balance("9999-12-31")
    return {
        "title": "現金流量表（直接法）",
        "start": start, "end": end,
        "sections": out,
        "net_change": round(total, 2),
        "begin_cash": begin,
        "end_cash": end_bal,
        "check": round(begin + total - end_bal, 2) == 0,
    }


def equity_statement(conn, start: str | None, end: str | None) -> dict:
    accts = [a for a in db.accounts(conn, True) if a["type"] == "equity"]
    RETAINED = _retained(conn)
    bal_used = balances(conn, None, end)
    accts = [a for a in accts if a["code"] in bal_used or a["code"] == RETAINED]
    cols = []
    seen = set()
    for a in accts:
        key = "retained" if a["code"] == RETAINED else a["code"]
        if key not in seen:
            seen.add(key)
            cols.append({"key": key, "name": "保留盈餘" if key == "retained" else a["name"]})
    opening_bal = balances(conn, None, _prev_day(start)) if start else {}
    period_bal = balances(conn, start, end)
    ni_before = net_income(conn, None, _prev_day(start)) if start else 0.0
    ni_period = net_income(conn, start, end)

    def amt(b: dict, code: str) -> float:
        return round(b[code]["c"] - b[code]["d"], 2) if code in b else 0.0

    opening, contrib, ni_row, other = {}, {}, {}, {}
    for c in cols:
        if c["key"] == "retained":
            opening[c["key"]] = round(amt(opening_bal, RETAINED) + ni_before, 2)
            ni_row[c["key"]] = ni_period
            other[c["key"]] = amt(period_bal, RETAINED)   # 股利分配、前期調整等
            contrib[c["key"]] = 0.0
        else:
            opening[c["key"]] = amt(opening_bal, c["key"])
            contrib[c["key"]] = amt(period_bal, c["key"])
            ni_row[c["key"]] = 0.0
            other[c["key"]] = 0.0
    closing = {k: round(opening[k] + contrib[k] + ni_row[k] + other[k], 2) for k in opening}

    def row(name, d):
        return {"name": name, "values": d, "total": round(sum(d.values()), 2)}

    return {
        "title": "權益變動表",
        "start": start, "end": end,
        "columns": cols,
        "rows": [
            row("期初餘額", opening),
            row("本期增資／股東投入", contrib),
            row("本期淨利（損）", ni_row),
            row("盈餘分配及其他調整", other),
            row("期末餘額", closing),
        ],
    }


def _sort_categories(groups) -> list[dict]:
    """支出分類在前、收入在後，金額大的在前；同名的「轉帳」列緊接在同一個分類後面。"""
    order = {"支出": 0, "收入": 1}
    head: dict[str, tuple] = {}
    for g in groups:
        k = (order.get(g["kind"], 2), -g["amount"])
        head[g["name"]] = min(head.get(g["name"], k), k)
    return sorted(groups, key=lambda g: (head[g["name"]], g["name"], order.get(g["kind"], 2)))


def advance_owner(e: dict) -> str:
    """代墊人：記在「列報人／單位」；沒填時，分類寫成「某某代墊」就用某某。"""
    who = (e.get("counterparty") or "").strip()
    if who:
        return who
    cat = (e.get("category") or "").strip()
    if cat.endswith("代墊") and len(cat) > 2:
        return cat[:-2]
    return "未填代墊人"


def advances(conn, end: str | None, accts: dict | None = None) -> dict:
    """代墊款科目（設定裡的「代墊款」科目及子科目）的往來，依代墊人彙總：代墊多少、還了多少、還欠多少。
    算到期末為止（不看期初），因為欠款是累計的。"""
    accts = accts or {a["code"]: a for a in db.accounts(conn, True)}
    base = db.get_settings(conn).get("acct_advance") or ""
    codes = {c for c in accts if base and (c == base or c.startswith(base + "-"))}
    people: dict[str, dict] = {}
    if codes:
        for e in db.list_entries(conn, None, end):
            net = round(sum(l["credit"] - l["debit"] for l in e["lines"] if l["account_code"] in codes), 2)
            if not net:
                continue
            who = advance_owner(e)
            p = people.setdefault(who, {"name": who, "advanced": 0.0, "repaid": 0.0, "items": []})
            if net > 0:
                p["advanced"] += net
            else:
                p["repaid"] += -net
            p["items"].append(dict(e, report_amount=net))   # 完整傳票（含分錄），展開後可以直接編輯
    out = []
    for p in people.values():
        p["advanced"] = round(p["advanced"], 2); p["repaid"] = round(p["repaid"], 2)
        p["balance"] = round(p["advanced"] - p["repaid"], 2)
        out.append(p)
    out.sort(key=lambda p: (p["name"] == "未填代墊人", -p["balance"]))
    name = accts.get(base, {}).get("name", "")
    return {"account": base, "account_name": name, "people": out}


def overview(conn, start: str | None, end: str | None) -> dict:
    """首頁儀表板：收入、支出、損益、現金、應付、按款項分類與狀態彙總。"""
    inc = income_statement(conn, start, end)
    bs = balance_sheet(conn, end)
    accts = {a["code"]: a for a in db.accounts(conn, True)}
    bal_all = balances(conn, None, end)
    cash = sum(bal_all[c]["d"] - bal_all[c]["c"] for c, a in accts.items() if a["cf"] == "cash" and c in bal_all)
    payable = sum(
        bal_all[c]["c"] - bal_all[c]["d"] for c, a in accts.items()
        if a["type"] == "liability" and a["subtype"] == "流動負債" and c in bal_all
    )
    receivable = sum(
        bal_all[c]["d"] - bal_all[c]["c"] for c, a in accts.items()
        if c in bal_all and a["type"] == "asset" and "應收" in a["name"] and "備抵" not in a["name"]
    )
    entries = db.list_entries(conn, start, end)
    by_cat: dict[str, dict] = {}
    by_status: dict[str, dict] = {}
    for e in entries:
        pl = e["kind"] in ("支出", "收入")
        # 沒有收入、費用的分錄（例如代墊付薪資：借 應付薪資／貸 代墊款），有填分類或狀態就一起列出，
        # 收支欄顯示「轉帳／付款…」，金額不算進累計支出
        if pl or e["category"]:
            k = e["category"] or ("未分類" + e["kind"])
            g = by_cat.setdefault((k, e["kind"]), {"name": k, "kind": e["kind"], "amount": 0.0, "count": 0, "statuses": set()})
            g["amount"] += e["report_amount"]; g["count"] += 1
            if e["status"]:
                g["statuses"].add(e["status"])
        if pl or e["status"]:
            sk = e["status"] or "（未填）"
            s = by_status.setdefault((sk, e["kind"]), {"name": sk, "kind": e["kind"], "amount": 0.0, "count": 0})
            s["amount"] += e["report_amount"]; s["count"] += 1
    for g in by_cat.values():
        g["statuses"] = "、".join(sorted(g["statuses"]))
        g["amount"] = round(g["amount"], 2)
    monthly: dict[str, dict] = {}
    for e in entries:
        m = e["date"][:7]
        mm = monthly.setdefault(m, {"month": m, "income": 0.0, "expense": 0.0})
        if e["kind"] == "收入":
            mm["income"] += e["report_amount"]
        elif e["kind"] == "支出":
            mm["expense"] += e["report_amount"]
    return {
        "start": start, "end": end,
        "total_revenue": inc["total_revenue"],
        "total_expense": inc["total_expense"],
        "net_income": inc["net_income"],
        "cash": round(cash, 2),
        "payable": round(payable, 2),
        "receivable": round(receivable, 2),
        "total_assets": bs["total_assets"],
        "by_category": _sort_categories(by_cat.values()),
        "advances": advances(conn, end, accts),
        "by_status": sorted(by_status.values(), key=lambda g: -g["amount"]),
        "expense_by_account": [i for g in inc["expense"] for i in g["items"]],
        "monthly": [monthly[k] for k in sorted(monthly) if monthly[k]["income"] or monthly[k]["expense"]],
        "entry_count": len(entries),
    }


# ---------------------------------------------------------------- 科目餘額表、明細分類帳

GROUP_NAMES = {"1": "資產", "2": "負債", "3": "權益", "4": "營業收入", "5": "營業成本",
               "6": "營業費用", "7": "營業外收益及費損", "8": "其他綜合損益"}


def _opening_start(start: str) -> str:
    """損益科目的期初從「期初日所在年度 1/1」起算（以前年度損益已結轉到累積盈虧）。"""
    return start[:4] + "-01-01"


def _opening_balances(conn, accts: dict, start: str | None) -> dict[str, float]:
    """各科目期初餘額（借正貸負）。以前年度損益併入累積盈虧，讓期初借貸仍然平衡。"""
    if not start:
        return {}
    prev = _prev_day(start)
    all_before = balances(conn, None, prev)
    year_start = _opening_start(start)
    this_year = balances(conn, year_start, prev) if year_start <= prev else {}
    out: dict[str, float] = {}
    carried = 0.0
    for code, b in all_before.items():
        t = accts.get(code, {}).get("type", "asset")
        if t in ("revenue", "expense"):
            y = this_year.get(code, {"d": 0, "c": 0})
            out[code] = round(y["d"] - y["c"], 2)
            carried += (b["d"] - b["c"]) - (y["d"] - y["c"])
        else:
            out[code] = round(b["d"] - b["c"], 2)
    carried = round(carried, 2)
    if carried:
        r = _retained(conn)
        out[r] = round(out.get(r, 0) + carried, 2)
    return out


def trial_balance(conn, start: str | None, end: str | None, level: str = "detail", show_zero: bool = False) -> dict:
    """科目餘額表：期初餘額、本期借方、本期貸方、期末餘額（分借餘／貸餘）。

    level: detail＝明細（子目逐一列出，科目列為小計）／account＝只列 4 碼科目
    """
    accts = {a["code"]: a for a in db.accounts(conn, True)}
    opening = _opening_balances(conn, accts, start)
    period = balances(conn, start, end)
    leaf: dict[str, dict] = {}
    for code in set(opening) | set(period):
        o = opening.get(code, 0.0)
        p = period.get(code, {"d": 0, "c": 0})
        leaf[code] = {"open": o, "d": round(p["d"], 2), "c": round(p["c"], 2)}
    for code in leaf:   # 分錄裡有、但科目表沒有的代號也要顯示
        accts.setdefault(code, {"code": code, "name": "（科目表找不到）", "type": "asset", "parent": "", "has_children": 0})

    def row(code, v, kind):
        end_bal = round(v["open"] + v["d"] - v["c"], 2)
        a = accts.get(code, {"name": code})
        return {
            "code": code, "name": a["name"], "kind": kind,
            "open_d": v["open"] if v["open"] > 0 else 0, "open_c": -v["open"] if v["open"] < 0 else 0,
            "d": v["d"], "c": v["c"],
            "end_d": end_bal if end_bal > 0 else 0, "end_c": -end_bal if end_bal < 0 else 0,
        }

    def nonzero(v):
        return show_zero or v["open"] or v["d"] or v["c"]

    # 4 碼科目彙總（本身＋子目）
    base: dict[str, dict] = {}
    for code, v in leaf.items():
        b = base.setdefault(code.split("-")[0], {"open": 0.0, "d": 0.0, "c": 0.0, "children": []})
        b["open"] = round(b["open"] + v["open"], 2)
        b["d"] = round(b["d"] + v["d"], 2)
        b["c"] = round(b["c"] + v["c"], 2)
        if "-" in code:
            b["children"].append(code)
    if show_zero:
        for code, a in accts.items():
            if not a.get("active", 1):
                continue
            b = base.setdefault(code.split("-")[0], {"open": 0.0, "d": 0.0, "c": 0.0, "children": []})
            if "-" in code and code not in b["children"]:
                b["children"].append(code)

    groups = []
    for g in sorted({c[0] for c in base}):
        rows, tot = [], {"open": 0.0, "d": 0.0, "c": 0.0}
        for bc in sorted(c for c in base if c[0] == g):
            b = base[bc]
            if not nonzero(b):
                continue
            for k in tot:
                tot[k] = round(tot[k] + b[k], 2)
            if level == "detail" and b["children"]:
                rows.append(row(bc, b, "parent"))
                if bc in leaf and nonzero(leaf[bc]):
                    r = row(bc, leaf[bc], "child")
                    r["name"] += "（未分子目）"
                    rows.append(r)
                for ch in sorted(b["children"]):
                    v = leaf.get(ch, {"open": 0.0, "d": 0.0, "c": 0.0})
                    if nonzero(v):
                        rows.append(row(ch, v, "child"))
            else:
                rows.append(row(bc, b, "account"))
        if rows:
            t = row("", tot, "group")
            t["name"] = GROUP_NAMES.get(g, g) + "合計"
            groups.append({"key": g, "name": GROUP_NAMES.get(g, g), "rows": rows, "total": t})
    keys = ["open_d", "open_c", "d", "c", "end_d", "end_c"]
    grand = {k: round(sum(g["total"][k] for g in groups), 2) for k in keys}
    return {
        "title": "科目餘額表", "start": start, "end": end, "level": level,
        "groups": groups, "grand": grand,
        "balanced": {
            "open": round(grand["open_d"] - grand["open_c"], 2) == 0,
            "period": round(grand["d"] - grand["c"], 2) == 0,
            "end": round(grand["end_d"] - grand["end_c"], 2) == 0,
        },
        "note": "損益科目的期初餘額從期初日所在年度 1/1 起算，以前年度損益併入累積盈虧。" if start else "",
    }


def ledger(conn, code: str, start: str | None, end: str | None) -> dict:
    """明細分類帳：某科目（含子目）在期間內的每一筆，附累計餘額。"""
    accts = {a["code"]: a for a in db.accounts(conn, True)}
    codes = [c for c in accts if c == code or c.startswith(code + "-")] or [code]
    opening = _opening_balances(conn, accts, start)
    bal = round(sum(opening.get(c, 0.0) for c in codes), 2)
    sql = (f"SELECT e.id, e.date, e.description, e.counterparty, l.account_code, l.debit, l.credit, l.memo "
           f"FROM lines l JOIN entries e ON e.id=l.entry_id WHERE l.account_code IN ({','.join('?' * len(codes))})")
    args: list = list(codes)
    if start:
        sql += " AND e.date>=?"; args.append(start)
    if end:
        sql += " AND e.date<=?"; args.append(end)
    sql += " ORDER BY e.date, e.id, l.id"
    rows = [dict(r) for r in conn.execute(sql, args)]
    others: dict[int, list] = {}
    ids = sorted({r["id"] for r in rows})
    for i in range(0, len(ids), 500):
        part = ids[i:i + 500]
        for r in conn.execute(f"SELECT entry_id, account_code FROM lines WHERE entry_id IN ({','.join('?' * len(part))})", part):
            if r["account_code"] not in codes:
                others.setdefault(r["entry_id"], []).append(r["account_code"])
    open_bal = bal
    for r in rows:
        bal = round(bal + r["debit"] - r["credit"], 2)
        r["balance"] = bal
        r["account_name"] = accts.get(r["account_code"], {}).get("name", "")
        r["contra"] = "、".join(f"{c} {accts.get(c, {}).get('name', '')}" for c in dict.fromkeys(others.get(r["id"], [])))
    a = accts.get(code, {"name": code})
    return {"title": "明細分類帳", "code": code, "name": a["name"], "start": start, "end": end,
            "opening": open_bal, "rows": rows, "closing": bal,
            "total_d": round(sum(r["debit"] for r in rows), 2), "total_c": round(sum(r["credit"] for r in rows), 2)}
