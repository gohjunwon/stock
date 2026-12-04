# -*- coding: utf-8 -*-
"""
투자 대가 5인의 관점으로 고른 TOP 10 (AI 사용 없음, 숫자 규칙만 사용)

  · 워런 버핏      : 높은 자기자본이익률(ROE)·이익률, 꾸준한 이익, 적은 부채, 현금창출력 대비 적당한 가격
  · 벤저민 그레이엄 : 싼 가격(PER·PBR), 튼튼한 재무(유동비율·부채), 꾸준한 이익 — 『현명한 투자자』 방어적 투자자 기준
  · 피터 린치      : 성장률에 비해 싼 주식(PEG < 1), 적당한 성장(10~30%), 적은 부채
  · 조엘 그린블랫  : 마법공식 — 이익수익률(EBIT/기업가치)과 자본수익률(ROC) 순위의 합
  · 스탠리 드러켄밀러: 강한 주가 추세(모멘텀·200일선 위), 매출·이익 성장과 그 가속, 큰손 자금 유입

대상: 모건스탠리 13F 보유 종목 중 미국 상장 일반 기업, 시가총액 50억 달러 이상
재무: SEC XBRL frames (공식, 전 상장사 일괄)
주가 추세: 모건스탠리 13F의 최근 5개 분기말 가격(공식 자료)
"""
import math
import time
from datetime import timedelta

import update as U

FUND_FILE = U.os.path.join(U.ROOT, "fundamentals.json")
PRICE_FILE = U.os.path.join(U.ROOT, "prices.json")
MIN_MC = 5000            # 백만 달러 (= 50억 달러)
NOW = U.NOW

DUR = {  # 기간(연간) 항목: 이름 → 후보 개념들(앞쪽 우선)
    "rev": ["Revenues", "RevenueFromContractWithCustomerExcludingAssessedTax", "SalesRevenueNet",
            "RevenuesNetOfInterestExpense", "RevenueFromContractWithCustomerIncludingAssessedTax"],
    "ni": ["NetIncomeLoss", "ProfitLoss"],
    "oi": ["OperatingIncomeLoss"],
    "cfo": ["NetCashProvidedByUsedInOperatingActivities"],
    "capex": ["PaymentsToAcquirePropertyPlantAndEquipment"],
}
INST = {  # 시점 항목
    "eq": ["StockholdersEquity", "StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest"],
    "assets": ["Assets"],
    "liab": ["Liabilities"],
    "ca": ["AssetsCurrent"],
    "cl": ["LiabilitiesCurrent"],
    "ltd": ["LongTermDebtNoncurrent", "LongTermDebt", "LongTermDebtAndCapitalLeaseObligations",
            "LongTermDebtAndFinanceLeaseObligations", "LongTermNotesPayable", "SeniorLongTermNotes",
            "UnsecuredLongTermDebt", "LongTermDebtFairValue", "DebtInstrumentCarryingAmount"],
    "cash": ["CashAndCashEquivalentsAtCarryingValue", "CashCashEquivalentsRestrictedCashAndRestrictedCashEquivalents"],
    "ppe": ["PropertyPlantAndEquipmentNet"],
}
FIN_SECTORS = {"금융", "부동산", "유틸리티"}
NOT_COMMON = U.re.compile(r"\bNOTES?\b|\bNT\b|\bDEB|\bBOND|\bPFD\b|\bPREF|PREFERRED|\bDEP SHS|\bWT\b|WARRANT|\bRIGHTS?\b|"
                          r"\bUNITS?\b|%|\bSR\b|\bSUB\b|\bJR\b|\bSUBORD|\bLKD\b|LINKED|\bETN\b|\bCAL\b", U.re.I)


# ---------------------------------------------------------------- 재무 (SEC frames)
def frame(concept, period, unit="USD"):
    r = U.sec_get(f"https://data.sec.gov/api/xbrl/frames/us-gaap/{concept}/{unit}/{period}.json", tries=2, timeout=90)
    if r is None:
        return {}
    try:
        return {str(row["cik"]): row["val"] for row in r.json().get("data", []) if row.get("val") is not None}
    except Exception:
        return {}


def load_fundamentals(keep_ciks):
    """주 1회 새로 받음. cik → {'rev':{년:값}, 'ni':{...}, ..., 'eq':값, ...}"""
    fd = U.load_json(FUND_FILE, {})
    meta = fd.get("_meta", {})
    fresh = meta.get("day", "") >= (NOW - timedelta(days=7)).strftime("%Y-%m-%d") and meta.get("v") == 2
    if fresh and fd.get("d"):
        return fd["d"], meta
    y = NOW.year
    years = [y - 4, y - 3, y - 2, y - 1]           # 완결된 최근 4개 연도 (예: 2022~2025)
    data = {}
    t0 = time.time()
    for key, concepts in DUR.items():
        for yr in years:
            got = {}
            for c in reversed(concepts):           # 뒤 후보 → 앞 후보가 덮어씀(앞쪽 우선)
                got.update(frame(c, f"CY{yr}"))
            for cik, v in got.items():
                if cik in keep_ciks:
                    data.setdefault(cik, {}).setdefault(key, {})[str(yr)] = v
    # 시점 항목: 최근 분기말 → 오래된 것부터 덮어쓰기
    q = (NOW.month - 1) // 3          # 지난 분기 번호(0이면 작년 4분기)
    periods = []
    yy, qq = NOW.year, q
    for _ in range(3):
        if qq <= 0:
            qq += 4
            yy -= 1
        periods.append(f"CY{yy}Q{qq}I")
        qq -= 1
    for key, concepts in INST.items():
        for p in reversed(periods):
            got = {}
            for c in reversed(concepts):
                got.update(frame(c, p))
            for cik, v in got.items():
                if cik in keep_ciks:
                    data.setdefault(cik, {})[key] = v
    for yr in years:
        for cik, v in frame("EarningsPerShareDiluted", f"CY{yr}", "USD-per-shares").items():
            if cik in keep_ciks:
                data.setdefault(cik, {}).setdefault("eps", {})[str(yr)] = v
    meta = {"day": NOW.strftime("%Y-%m-%d"), "years": years, "inst": periods, "v": 2}
    U.save_json(FUND_FILE, {"_meta": meta, "d": data})
    U.log(f"대가: SEC 재무 {len(data)}개 회사 ({time.time() - t0:.0f}초)")
    return data, meta


# ---------------------------------------------------------------- 주가 (Stooq 공개 CSV)
def stooq_symbol(tk):
    return tk.lower().replace(".", "-").replace("/", "-") + ".us"


def load_prices(tickers, budget_sec=150):
    """하루 한 번(평일) 종목별 일봉을 받아 지표만 저장합니다."""
    pf = U.load_json(PRICE_FILE, {})
    today = NOW.strftime("%Y-%m-%d")
    stale = [t for t in tickers if pf.get(t, {}).get("got") != today]
    t0, n, fail = time.time(), 0, 0
    for tk in stale:
        if time.time() - t0 > budget_sec:
            break
        try:
            r = U.WEB.get(f"https://stooq.com/q/d/l/?s={stooq_symbol(tk)}&i=d", timeout=20)
            txt = r.text
        except Exception:
            fail += 1
            if fail >= 5 and n == 0:
                break
            continue
        if "limit" in txt.lower()[:200]:
            U.log("대가: Stooq 하루 한도에 걸림 → 남은 종목은 다음에")
            break
        rows = [l.split(",") for l in txt.strip().splitlines()[1:] if l.count(",") >= 4]
        closes = []
        for p in rows[-260:]:
            try:
                closes.append((p[0], float(p[4])))
            except ValueError:
                pass
        if len(closes) < 60:
            fail += 1
            pf[tk] = {"got": today, "none": 1}
            if fail >= 5 and n == 0:
                U.log("대가: Stooq 응답 없음 → 13F 분기말 주가로 대신 (응답 앞부분: " + U.re.sub(r"\s+", " ", txt[:80]) + ")")
                break
            continue
        c = [x[1] for x in closes]
        last = c[-1]

        def ret(k):
            return round(last / c[-k - 1] - 1, 4) if len(c) > k else None
        pf[tk] = {"got": today, "d": closes[-1][0], "p": last,
                  "ma200": round(sum(c[-200:]) / len(c[-200:]), 4), "ma50": round(sum(c[-50:]) / 50, 4),
                  "r3": ret(63), "r6": ret(126), "r12": ret(250) if len(c) > 250 else ret(len(c) - 1),
                  "hi": max(c[-250:])}
        n += 1
        time.sleep(0.25)
    U.save_json(PRICE_FILE, pf)
    have = sum(1 for t in tickers if pf.get(t, {}).get("p"))
    U.log(f"대가: 주가 새로 {n}개, 보유 {have}/{len(tickers)}개 ({time.time() - t0:.0f}초)")
    return pf


# ---------------------------------------------------------------- 13F 분기말 주가 이력 (공식 자료)
Q13_FILE = U.os.path.join(U.ROOT, "prices13f.json")


def load_13f_prices(f13):
    """최근 5개 분기말 주가(13F 평가액 ÷ 주식수). 지난 분기들은 한 번만 읽어 저장합니다."""
    store = U.load_json(Q13_FILE, {})
    cur = {h["c"]: h["v"] / h["s"] for h in f13["holdings"] if h["s"]}
    prv = {h["c"]: h["pv"] / h["ps"] for h in f13["holdings"] + f13["exits"] if h["ps"]}
    lp, pp = f13["latest"].get("period"), f13["prev"].get("period")
    store[lp], store[pp] = {k: round(v, 4) for k, v in cur.items()}, {k: round(v, 4) for k, v in prv.items()}
    lst = [f for f in U.list_filings("13F-HR", max_pages=1) if f.get("filing-type") == "13F-HR"]
    periods = [lp, pp]
    t0 = time.time()
    for f in lst:
        if len(periods) >= 5 or time.time() - t0 > 240:
            break
        acc = f["accession-number"]
        if acc in (f13["latest"].get("acc"), f13["prev"].get("acc")):
            continue
        known = next((p for p, v in store.items() if isinstance(v, dict) and v.get("_acc") == acc), None)
        if known:
            if known not in periods:
                periods.append(known)
            continue
        try:
            q = U.parse_13f(acc)
        except Exception as e:
            U.log(f"대가: 지난 13F 읽기 실패 {acc}: {e}")
            continue
        if not q["period"] or q["period"] in periods:
            continue
        d = {c: round(x["v"] / x["s"], 4) for c, x in q["rows"].items() if x["s"]}
        d["_acc"] = acc
        store[q["period"]] = d
        periods.append(q["period"])
    periods = sorted(set(periods), reverse=True)[:5]
    for p in [p for p in store if p not in periods]:
        del store[p]
    U.save_json(Q13_FILE, store)
    U.log(f"대가: 13F 분기말 주가 {len(periods)}개 분기 ({', '.join(periods)})")
    return [store[p] for p in periods], periods


def q_momentum(cusip, hist):
    """분기말 가격으로 3·6·12개월 수익률과 '1년 평균선 위' 여부. 주식분할 의심(한 분기 3배 이상 변동)은 버림."""
    px = [q.get(cusip) for q in hist]
    for a, b in zip(px, px[1:]):
        if a and b and (a / b > 3 or a / b < 1 / 3):
            return {}
    out = {}
    if px[0]:
        for k, i in (("r3", 1), ("r6", 2), ("r12", 4)):
            if len(px) > i and px[i]:
                out[k] = round(px[0] / px[i] - 1, 4)
        vals = [p for p in px if p]
        if len(vals) >= 3:
            out["above"] = px[0] > sum(vals) / len(vals)
    return out


# ---------------------------------------------------------------- 점수 계산 도우미
def pct_rank(values, higher_better=True):
    """값 목록 → 백분위(0~1). None은 0.5(중간)로."""
    idx = [(v, i) for i, v in enumerate(values) if v is not None and not (isinstance(v, float) and math.isnan(v))]
    idx.sort(key=lambda x: x[0], reverse=not higher_better)
    out = [0.5] * len(values)
    n = len(idx)
    for r, (_, i) in enumerate(idx):
        out[i] = (r + 0.5) / n if n else 0.5
    return out


def cagr(a, b, years):
    if a is None or b is None or a <= 0 or b <= 0 or years <= 0:
        return None
    return (b / a) ** (1 / years) - 1


def growth3(vals):
    """가장 오래된 양수 값 → 최근 값의 연평균 성장률(최대 3년)."""
    if not vals or vals[-1] is None or vals[-1] <= 0:
        return None
    for i, v in enumerate(vals[:-1]):
        if v is not None and v > 0:
            return cagr(v, vals[-1], len(vals) - 1 - i)
    return None


def ser(d, key, years):
    s = d.get(key) or {}
    return [s.get(str(y)) for y in years]


def build(f13, sector_names, cache=None):
    smap = U.load_json(U.SECTOR_FILE, {})
    t2c = smap.get("t2c", {})
    rows, seen_cik = [], {}
    for h in sorted(f13["holdings"], key=lambda x: -x["v"]):
        sec = sector_names[h.get("sx", 12)] if h.get("sx") is not None else "기타"
        if sec in ("ETF·펀드", "기타") or not h.get("tk") or not h.get("mc") or h["mc"] < MIN_MC or h.get("adr"):
            continue
        if NOT_COMMON.search(h.get("cl") or "") or NOT_COMMON.search(h.get("n") or ""):
            continue                       # 채권·노트·우선주·워런트 등은 보통주가 아님
        cik = t2c.get(U.re.sub(r"[./]", "-", h["tk"].upper()))
        if not cik or cik in seen_cik:
            continue                       # 같은 회사는 보유액이 가장 큰 종목 하나만
        seen_cik[cik] = 1
        rows.append({"h": h, "cik": cik, "sec": sec})
    if not rows:
        return None
    fund, meta = load_fundamentals({r["cik"] for r in rows})
    prices = {}      # Stooq는 GitHub 서버에서 가격 대신 웹페이지를 돌려줘 쓰지 않음 → 13F 분기말 가격 사용
    try:
        qhist, qperiods = load_13f_prices(f13)
    except Exception as e:
        U.log(f"대가: 13F 주가 이력 실패 {e}")
        qhist, qperiods = [], []
    years = meta.get("years") or [NOW.year - 4, NOW.year - 3, NOW.year - 2, NOW.year - 1]

    items = []
    for r in rows:
        h, f = r["h"], fund.get(r["cik"], {})
        rev, ni, oi = ser(f, "rev", years), ser(f, "ni", years), ser(f, "oi", years)
        eps = ser(f, "eps", years)
        ni_last, rev_last, oi_last = ni[-1], rev[-1], oi[-1]
        eq = f.get("eq")
        if ni_last is None or rev_last is None or eq is None:
            continue
        # 현재 시가총액: 13F 시총 × (오늘 주가 / 분기말 주가)
        p13 = h["v"] / h["s"] if h["s"] else None
        pr = prices.get(h["tk"], {})
        mc = h["mc"] * 1e6
        price_src = "13F"
        if pr.get("p") and p13:
            ratio = pr["p"] / p13
            if 0.2 < ratio < 5:
                mc *= ratio
                price_src = "daily"
        cfo = (f.get("cfo") or {}).get(str(years[-1]))
        capex = (f.get("capex") or {}).get(str(years[-1])) or 0
        fcf = (cfo - capex) if cfo is not None else None
        ltd_known = f.get("ltd") is not None
        ltd, cash = f.get("ltd") or 0, f.get("cash") or 0
        ca, cl, liab, ppe = f.get("ca"), f.get("cl"), f.get("liab"), f.get("ppe")
        fin = r["sec"] in FIN_SECTORS
        pos_years = [x for x in ni if x is not None]
        m = {
            "roe": ni_last / eq if eq > 0 else None,
            "om": oi_last / rev_last if (oi_last is not None and rev_last > 0) else None,
            "fcfy": fcf / mc if fcf is not None else None,
            "pe": mc / ni_last if ni_last > 0 else None,
            "pb": mc / eq if eq > 0 else None,
            "de": (liab / eq) if (liab is not None and eq > 0) else None,
            "debt_ni": (ltd / ni_last if ni_last > 0 else None) if ltd_known else None,
            "cr": (ca / cl) if (ca and cl) else None,
            "ncav_ok": (ca - cl - ltd) >= 0 if (ca is not None and cl is not None) else None,
            "rg1": (rev[-1] / rev[-2] - 1) if (rev[-2] and rev[-2] > 0) else None,
            "rg0": (rev[-2] / rev[-3] - 1) if (rev[-2] and rev[-3] and rev[-3] > 0) else None,
            "eg3": growth3(eps) if growth3(eps) is not None else growth3(ni),
            "eg1": (ni[-1] / ni[-2] - 1) if (ni[-2] and ni[-2] > 0) else None,
            "steady": len(pos_years) >= 3 and all(x > 0 for x in pos_years),
            "ey": oi_last / (mc + ltd - cash) if (oi_last is not None and mc + ltd - cash > 0) else None,
            "netcash": (cash - ltd) / mc if ltd_known else None,
            "r6": pr.get("r6"), "r12": pr.get("r12"), "r3": pr.get("r3"),
            "above200": (pr["p"] > pr["ma200"]) if pr.get("p") and pr.get("ma200") else None,
            "graham": math.sqrt(22.5 * ni_last * eq) / mc if (ni_last > 0 and eq > 0) else None,
        }
        if price_src != "daily" and qhist:
            qm = q_momentum(h["c"], qhist)                    # 일봉이 없으면 13F 분기말 가격으로
            m["r3"], m["r6"], m["r12"] = qm.get("r3"), qm.get("r6"), qm.get("r12")
            m["above200"] = qm.get("above")
        if ca is not None and cl is not None and ppe is not None and (max(ca - cl, 0) + ppe) > 0:
            cap_base = max(ca - cl, 0) + ppe       # 그린블랫 원래 정의: 순운전자본 + 순유형자산
        else:
            cap_base = eq + ltd - cash             # 자료가 없으면 투하자본으로 대신
        m["roc"] = oi_last / cap_base if (oi_last is not None and cap_base > 0) else None
        m["peg"] = (m["pe"] / (m["eg3"] * 100)) if (m["pe"] and m["eg3"] and m["eg3"] > 0) else None
        items.append({"h": h, "sec": r["sec"], "fin": fin, "m": m, "mc": mc, "ps": price_src})
    if len(items) < 20:
        return None
    M = lambda k: [it["m"][k] for it in items]

    # ---- 워런 버핏
    p_roe, p_om, p_fcfy = pct_rank(M("roe")), pct_rank(M("om")), pct_rank(M("fcfy"))
    p_debt = pct_rank([x if x is not None and x >= 0 else None for x in M("debt_ni")], higher_better=False)
    p_eg3, p_mc = pct_rank(M("eg3")), pct_rank([it["mc"] for it in items])
    # ---- 그레이엄
    p_gr = pct_rank(M("graham"))
    # ---- 린치
    p_peg = pct_rank([x if x and x > 0 else None for x in M("peg")], higher_better=False)
    p_de = pct_rank(M("de"), higher_better=False)
    p_nc = pct_rank(M("netcash"))
    # ---- 그린블랫
    p_ey, p_roc = pct_rank(M("ey")), pct_rank(M("roc"))
    # ---- 드러켄밀러
    mom = [(it["m"]["r12"] if it["m"]["r12"] is not None else (it["m"]["r6"] if it["m"]["r6"] is not None else it["m"]["r3"])) for it in items]
    p_mom, p_r6 = pct_rank(mom), pct_rank([it["m"]["r6"] if it["m"]["r6"] is not None else it["m"]["r3"] for it in items])
    p_rg = pct_rank(M("rg1"))
    p_acc = pct_rank([(it["m"]["rg1"] - it["m"]["rg0"]) if (it["m"]["rg1"] is not None and it["m"]["rg0"] is not None) else None for it in items])
    p_eg1 = pct_rank(M("eg1"))

    for i, it in enumerate(items):
        m, fin = it["m"], it["fin"]
        S, why = {}, {}
        # 버핏
        if m["steady"] and m["roe"] is not None and m["roe"] > 0:
            sc = 25 * p_roe[i] + 15 * p_om[i] + 15 * p_debt[i] + 20 * p_fcfy[i] + 15 * p_eg3[i] + 10 * p_mc[i]
            ok = [m["roe"] >= 0.15, m["debt_ni"] is not None and m["debt_ni"] <= 4, (m["fcfy"] or 0) > 0]
            S["b"] = round(sc * (0.7 + 0.1 * sum(ok)), 1)
            why["b"] = f"ROE {m['roe']*100:.0f}%" + (f" · 영업이익률 {m['om']*100:.0f}%" if m["om"] is not None else "") + \
                (f" · 잉여현금 수익률 {m['fcfy']*100:.1f}%" if m["fcfy"] is not None else "") + \
                (f" · 장기부채 = 이익 {m['debt_ni']:.1f}년치" if m["debt_ni"] is not None else " · 장기부채 자료 없음")
        # 그레이엄
        if m["steady"] and m["pe"]:
            checks = [m["pe"] <= 15, (m["pb"] or 99) <= 1.5 or (m["pe"] * (m["pb"] or 99)) <= 22.5,
                      (m["eg3"] or -1) >= 0]
            if not fin:
                checks += [(m["cr"] or 0) >= 2, bool(m["ncav_ok"])]
            S["g"] = round(70 * sum(checks) / len(checks) + 30 * p_gr[i], 1)
            why["g"] = f"PER {m['pe']:.1f}배" + (f" · PBR {m['pb']:.1f}배" if m["pb"] else "") + \
                (f" · 유동비율 {m['cr']:.1f}" if (m["cr"] and not fin) else "") + f" · 기준 {sum(checks)}/{len(checks)}개 통과"
        # 린치
        if m["pe"] and m["eg3"] is not None and 0.05 <= m["eg3"] <= 0.6:
            sweet = 1.0 if 0.10 <= m["eg3"] <= 0.30 else 0.5
            S["l"] = round(45 * p_peg[i] + 20 * sweet + 20 * p_de[i] + 15 * p_nc[i], 1)
            why["l"] = (f"PEG {m['peg']:.2f}" if m["peg"] else "PEG -") + f" (PER {m['pe']:.0f} ÷ 이익성장 {m['eg3']*100:.0f}%)" + \
                (" · 순현금" if (m["netcash"] or 0) > 0 else "")
        # 그린블랫
        if not fin and m["ey"] is not None and m["roc"] is not None and m["ey"] > 0:
            S["gr"] = round(50 * p_ey[i] + 50 * p_roc[i], 1)
            why["gr"] = f"이익수익률 {m['ey']*100:.1f}% · 자본수익률 {m['roc']*100:.0f}%"
        # 드러켄밀러
        if (m["rg1"] or 0) > 0:
            sc = 30 * p_mom[i] + 10 * p_r6[i] + 20 * p_rg[i] + 15 * p_acc[i] + 15 * p_eg1[i]
            sc += 10 if m["above200"] else (0 if m["above200"] is False else 5)
            if it["h"].get("tv", 0) > 0:
                sc = min(100, sc + 3)            # 큰손(모건스탠리) 자금 유입
            S["d"] = round(sc, 1)
            mo = m["r12"] if m["r12"] is not None else m["r6"] if m["r6"] is not None else m["r3"]
            lab = "1년" if m["r12"] is not None else "6개월" if m["r6"] is not None else "3개월"
            why["d"] = (f"주가 {lab} {mo*100:+.0f}%" if mo is not None else "주가 -") + \
                ((" · 200일선 위" if it["ps"] == "daily" else " · 1년 평균가 위") if m["above200"] else
                 (" · 200일선 아래" if it["ps"] == "daily" else " · 1년 평균가 아래") if m["above200"] is False else "") + \
                f" · 매출 성장 {m['rg1']*100:.0f}%" + \
                (" (가속)" if (m["rg0"] is not None and m["rg1"] > m["rg0"]) else "")
        it["S"], it["why"] = S, why
        vals = list(S.values())
        # 종합: 5명 중 4명 이상이 평가할 수 있는 종목만, 빠진 사람 몫은 0점
        it["total"] = round(sum(vals) / 5, 1) if len(vals) >= 4 else None
        it["agree"] = sum(1 for v in vals if v >= 60)

    def pack(it, key=None):
        h, m = it["h"], it["m"]
        r = lambda x, k=3: None if x is None else round(x, k)
        return {"tk": h["tk"], "n": h["n"], "c": h["c"], "sec": it["sec"], "mc": round(it["mc"] / 1e6),
                "S": it["S"], "why": it["why"], "t": it.get("total"), "ag": it["agree"], "ps": it["ps"],
                "m": {"roe": r(m["roe"]), "pe": r(m["pe"], 1), "pb": r(m["pb"], 2), "peg": r(m["peg"], 2),
                      "eg3": r(m["eg3"]), "rg1": r(m["rg1"]), "mom": r(m["r12"] if m["r12"] is not None else m["r6"] if m["r6"] is not None else m["r3"])},
                "ms": h.get("st"), "tv": h.get("tv", 0)}

    ranked = sorted([it for it in items if it["total"] is not None], key=lambda it: -it["total"])
    for r_, it in enumerate(ranked):
        it["rank"] = r_ + 1
    overall = ranked[:10]
    by = {}
    for k in ("b", "d", "l", "g", "gr"):
        by[k] = [pack(it) for it in sorted([it for it in items if k in it["S"]], key=lambda it: -it["S"][k])[:10]]
    top = [pack(it) for it in overall]

    # ---- 지난번 선정 종목 점검: 지금도 각 투자자 관점에서 매수인지 매도인지
    review, prev_date = [], None
    snap = {"date": NOW.strftime("%Y-%m-%d %H:%M UTC"), "top": [x["tk"] for x in top],
            "by": {k: [x["tk"] for x in v] for k, v in by.items()}}
    if cache is not None:
        hist = cache.setdefault("guru_hist", [])
        prev = hist[-1] if hist else None
        if prev:
            prev_date = prev["date"]
            idx = {it["h"]["tk"]: it for it in items}
            lists = {"all": prev.get("top", [])}
            lists.update(prev.get("by", {}))
            seen = {}
            for lk, tks in lists.items():
                for rk, tk in enumerate(tks):
                    seen.setdefault(tk, {})[lk] = rk + 1
            for tk, was in seen.items():
                it = idx.get(tk)
                v = {}
                for k in ("b", "d", "l", "g", "gr"):
                    v[k] = verdict(it, k)
                buys = sum(1 for x in v.values() if x == "buy")
                sells = sum(1 for x in v.values() if x == "sell")
                review.append({
                    "tk": tk, "n": it["h"]["n"] if it else "", "was": was, "v": v,
                    "S": it["S"] if it else {}, "t": it.get("total") if it else None, "rank": it.get("rank") if it else None,
                    "all": "buy" if buys >= 3 else "sell" if sells >= 3 else "hold",
                    "out": None if it else "분석 대상에서 빠짐(시총 50억 달러 미만·자료 없음 등)",
                })
            review.sort(key=lambda x: (min(x["was"].values()), x["tk"]))
        changed = (not prev) or prev.get("top") != snap["top"] or prev.get("by") != snap["by"] \
            or prev.get("date", "")[:10] != snap["date"][:10]
        if changed:
            hist.append(snap)
            del hist[:-30]
    daily = sum(1 for it in items if it["ps"] == "daily")
    return {"asOf": NOW.strftime("%Y-%m-%d %H:%M UTC"), "universe": len(items), "dailyPrice": daily,
            "years": years, "q13": qperiods, "top": top, "by": by, "review": review, "prevDate": prev_date}


def verdict(it, k):
    """투자자 k의 관점: 60점 이상 매수, 40~60 관망, 40 미만 매도, 원칙에 안 맞으면 매도, 평가 대상 아님은 na."""
    if it is None:
        return "na"
    if k in it["S"]:
        sc = it["S"][k]
        return "buy" if sc >= 60 else "hold" if sc >= 40 else "sell"
    if k == "gr" and it["fin"]:
        return "na"                # 그린블랫 공식은 금융·부동산·유틸리티를 처음부터 제외
    return "sell"                  # 필수 조건(흑자 지속·성장 범위·매출 성장 등)을 못 채움
