# -*- coding: utf-8 -*-
"""
투자 대가 5인의 관점으로 고른 TOP 10 (AI 사용 없음, 숫자 규칙만 사용)

  · 워런 버핏      : 높은 자기자본이익률(ROE)·이익률, 꾸준한 이익, 적은 부채, 현금창출력 대비 적당한 가격
  · 벤저민 그레이엄 : 싼 가격(PER·PBR), 튼튼한 재무(유동비율·부채), 꾸준한 이익 — 『현명한 투자자』 방어적 투자자 기준
  · 피터 린치      : 성장률에 비해 싼 주식(PEG < 1), 적당한 성장(10~30%), 적은 부채
  · 조엘 그린블랫  : 마법공식 — 이익수익률(EBIT/기업가치)과 자본수익률(ROC) 순위의 합
  · 스탠리 드러켄밀러: 강한 주가 추세(모멘텀·200일선 위), 매출·이익 성장과 그 가속, 큰손 자금 유입

대상: 버크셔 해서웨이·듀케인 패밀리 오피스 13F 보유 종목 중 미국 상장 일반 기업, 시가총액 10억 달러 이상
재무: SEC XBRL frames (공식, 전 상장사 일괄)
주가 추세: 두 기관 13F의 최근 5개 분기말 가격(공식 자료)
"""
import math
import time
from datetime import timedelta, date

import update as U

FUND_FILE = U.os.path.join(U.ROOT, "fundamentals.json")
MIN_MC = 1000            # 백만 달러 (= 10억 달러)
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


FLOW = {  # 기간 항목: 이름 → 후보 개념(앞쪽 우선), 단위
    "rev": (["Revenues", "RevenueFromContractWithCustomerExcludingAssessedTax", "RevenuesNetOfInterestExpense"], "USD"),
    "ni": (["NetIncomeLoss"], "USD"),
    "oi": (["OperatingIncomeLoss"], "USD"),
    "eps": (["EarningsPerShareDiluted"], "USD-per-shares"),
}
# 미래 실적 선행 신호(시점 값): 최근 분기말과 1·2년 전 같은 분기말을 따로 저장
LEAD = {
    "rpo": ["RevenueRemainingPerformanceObligation"],                       # 수주잔고(계약했지만 아직 매출 아님)
    "dr": ["ContractWithCustomerLiability", "DeferredRevenue",
           "ContractWithCustomerLiabilityCurrent", "DeferredRevenueCurrent"],  # 선수금·이연매출
    "inv": ["InventoryNet"],                                                 # 재고
    "ar": ["AccountsReceivableNetCurrent"],                                  # 매출채권
}
ANNUAL_ONLY = {"cfo": ["NetCashProvidedByUsedInOperatingActivities"], "capex": ["PaymentsToAcquirePropertyPlantAndEquipment"]}


def _put(data, keep, got, path):
    for cik, v in got.items():
        if cik in keep:
            d = data.setdefault(cik, {})
            for p in path[:-1]:
                d = d.setdefault(p, {})
            d[path[-1]] = v


def _fetch(concepts, period, unit="USD"):
    got = {}
    for c in reversed(concepts):          # 뒤 후보 → 앞 후보가 덮어씀(앞쪽 우선)
        got.update(frame(c, period, unit))
    return got


def last_quarter_end():
    """이미 끝난 가장 최근 분기 (연도, 분기)."""
    q = (NOW.month - 1) // 3
    return (NOW.year, q) if q > 0 else (NOW.year - 1, 4)


def load_fundamentals(keep_ciks):
    """SEC 분기·연간 실적. 전체는 주 1회, 가장 최근 분기·연간·재무상태는 실행할 때마다 다시 확인합니다.
    cik → {"A": {항목: {연도: 값}}, "Q": {항목: {"연도-분기": 값}}, 재무상태 항목: 값}"""
    fd = U.load_json(FUND_FILE, {})
    meta = fd.get("_meta", {})
    data = fd.get("d", {}) if meta.get("v") == 4 else {}
    keep = set(keep_ciks)
    t0 = time.time()
    Y, LQ = last_quarter_end()
    tried = set(meta.get("tried", []))
    full = not data or meta.get("day", "") < (NOW - timedelta(days=7)).strftime("%Y-%m-%d") or \
        len(keep - tried) > 20 or \
        (meta.get("Y"), meta.get("LQ")) != (Y, LQ)   # 새로 대상에 든 회사가 많거나, 분기가 바뀌면 전체 다시

    years = list(range(Y - 5, Y))                            # 연간: 최근 5개 연도
    qyears = list(range(Y - 3, Y + 1)) if full else [Y]       # 분기: 최근 4개 연도의 1~3분기 (빠른 확인은 올해만)
    ayears = years if full else [Y - 1]
    n = 0
    for key, (concepts, unit) in FLOW.items():
        for yr in ayears:
            _put(data, keep, _fetch(concepts, f"CY{yr}", unit), ["A", key, str(yr)]); n += 1
        for yr in qyears:
            for q in (1, 2, 3):
                if yr == Y and q > LQ:
                    continue
                _put(data, keep, _fetch(concepts, f"CY{yr}Q{q}", unit), ["Q", key, f"{yr}-{q}"]); n += 1
    for key, concepts in ANNUAL_ONLY.items():
        for yr in (ayears[-2:] if full else ayears):
            _put(data, keep, _fetch(concepts, f"CY{yr}"), ["A", key, str(yr)]); n += 1
    # 재무상태(시점): 최근 3개 분기말, 오래된 것부터 덮어쓰기 (빠른 확인은 최근 1개)
    periods, yy, qq = [], Y, LQ
    for _ in range(3 if full else 1):
        periods.append(f"CY{yy}Q{qq}I")
        qq -= 1
        if qq <= 0:
            qq, yy = 4, yy - 1
    for key, concepts in INST.items():
        for p in reversed(periods):
            _put(data, keep, _fetch(concepts, p), [key]); n += 1
    # 선행 신호: 최근 분기말(빠른 확인) + 1·2년 전 같은 분기말(전체 때)
    lead_periods = [(Y, LQ)] + ([(Y - 1, LQ), (Y - 2, LQ)] if full else [])
    for key, concepts in LEAD.items():
        for (yy, qq) in lead_periods:
            _put(data, keep, _fetch(concepts, f"CY{yy}Q{qq}I"), ["I", key, f"{yy}-{qq}"]); n += 1
    if full:
        meta = {"day": NOW.strftime("%Y-%m-%d"), "v": 4, "tried": sorted(keep)}
    meta.update({"checked": NOW.strftime("%Y-%m-%d %H:%M UTC"), "Y": Y, "LQ": LQ})
    U.save_json(FUND_FILE, {"_meta": meta, "d": data})
    U.log(f"대가: SEC 재무 {'전체' if full else '최근 분기'} 확인 {n}건, {len(data)}개 회사 ({time.time() - t0:.0f}초)")
    return data, meta


def ttm_series(f, key, Y):
    """최근 4개 분기 합(TTM)과 1년 전 TTM, 연간 값들. 분기 공시가 없으면 연간으로 대신.
    반환: (현재, 1년전, 2년전 연간, 기준 라벨, 연수 보정용 분기 수)"""
    T = (f.get("T") or {}).get(key)
    if T and T[0] is not None:            # 회계연도가 달력과 다른 회사: 회사별 자료로 직접 계산한 값
        return T[0], T[1], Y, T[3], f"{T[2][:4]}년 {int(T[2][5:7])}월까지 4개 분기"
    A = (f.get("A") or {}).get(key) or {}
    Q = (f.get("Q") or {}).get(key) or {}
    a = lambda y: A.get(str(y))

    def qsum(y, n):
        vals = [Q.get(f"{y}-{k}") for k in range(1, n + 1)]
        return None if any(v is None for v in vals) else sum(vals)

    def ttm(y, n):
        if n == 4:
            return a(y)
        base, qa, qb = a(y - 1), qsum(y, n), qsum(y - 1, n)
        return None if None in (base, qa, qb) else base + qa - qb
    for y, n in ((Y, 3), (Y, 2), (Y, 1), (Y - 1, 4), (Y - 1, 3), (Y - 1, 2), (Y - 1, 1), (Y - 2, 4)):
        cur = ttm(y, n)
        if cur is None:
            continue
        prev = ttm(y - 1, n)
        lab = f"{y}년 {n}분기까지 4개 분기" if n < 4 else f"{y}년 연간"
        return cur, prev, y, n, lab
    return None, None, None, None, None


def _d(x):
    return date(int(x[:4]), int(x[5:7]), int(x[8:10]))


def concept_ttm(cik, concepts, unit):
    """회사별 공시(companyconcept)에서 최근 4개 분기 합(TTM)과 1년 전 TTM을 직접 계산.
    TTM = 직전 회계연도 + 올해 누적 − 작년 같은 기간 누적. 반환 (현재, 1년전, 기준일) 또는 None
    후보 개념이 여럿이면 가장 최근 기준일까지 계산되는 것을 씁니다(예전에만 쓰던 개념 이름 배제)."""
    unit = unit.replace("-per-", "/")       # 회사별 자료는 'USD/shares' 표기
    best = None
    for c in concepts:
        r = U.sec_get(f"https://data.sec.gov/api/xbrl/companyconcept/CIK{int(cik):010d}/us-gaap/{c}.json", tries=2, timeout=40)
        if r is None:
            continue
        try:
            facts = r.json().get("units", {}).get(unit, [])
        except Exception:
            continue
        F = {}
        for u in facts:
            if u.get("start") and u.get("end") and u.get("val") is not None:
                F[(u["start"], u["end"])] = u["val"]
        if not F:
            continue
        dur = lambda k: (_d(k[1]) - _d(k[0])).days
        ann = {k: v for k, v in F.items() if 350 <= dur(k) <= 380}

        def near(a, b, tol=12):
            return abs((_d(a) - _d(b)).days) <= tol

        def ttm_at(end):
            for k, v in ann.items():
                if k[1] == end:
                    return v
            for k, v in sorted(((k, v) for k, v in F.items() if k[1] == end and 80 <= dur(k) < 350), key=lambda x: x[0][0]):
                fy = next((av for ak, av in ann.items() if near(ak[1], (_d(k[0]) - timedelta(days=1)).isoformat())), None)
                pk = next((pv for pk, pv in F.items() if abs(dur(pk) - dur(k)) <= 12
                           and 350 <= (_d(end) - _d(pk[1])).days <= 380), None)
                if fy is not None and pk is not None:
                    return fy + v - pk
            return None
        ends = sorted({k[1] for k in F}, reverse=True)
        for end in ends[:3]:
            cur = ttm_at(end)
            if cur is None:
                continue
            pend = next((e for e in ends if 350 <= (_d(end) - _d(e)).days <= 380), None)
            prev = ttm_at(pend) if pend else None
            if best is None or end > best[2]:
                best = (cur, prev, end)
            break
    return best


def fix_offcal(fund, ciks, cache, Y, LQ):
    """달력 분기 자료로는 최근 실적이 안 나오는 회사(6월·9월 결산 등)를 회사별 자료로 보충. 1주일마다 다시."""
    if cache is not None and cache.get("ttm_fix_v") != 2:
        cache["ttm_fix"], cache["ttm_fix_v"] = {}, 2
    store = cache.setdefault("ttm_fix", {}) if cache is not None else {}
    week = (NOW - timedelta(days=7)).strftime("%Y-%m-%d")
    t0, n = time.time(), 0
    for cik in ciks:
        f = fund.get(cik)
        if f is None:
            continue
        f.pop("T", None)
        _, _, ry, rn, _ = ttm_series(f, "rev", Y)
        if (ry, rn) in ((Y, LQ), (Y, LQ - 1)) or (LQ == 1 and (ry, rn) == (Y - 1, 4)):
            continue                       # 달력 분기 자료가 최신이면 그대로
        ent = store.get(cik)
        if not ent or ent.get("day", "") < week:
            if time.time() - t0 > 120:
                continue
            T = {}
            for key, (concepts, unit) in FLOW.items():
                cands = concepts + (["RevenueFromContractWithCustomerIncludingAssessedTax", "SalesRevenueNet"] if key == "rev" else [])
                res = concept_ttm(cik, cands, unit)
                if res:
                    T[key] = res
            ent = store[cik] = {"day": NOW.strftime("%Y-%m-%d"), "T": T}
            n += 1
        fresh = (NOW - timedelta(days=200)).strftime("%Y-%m-%d")
        T = {k: v for k, v in (ent.get("T") or {}).items() if v and v[2] >= fresh}
        if "rev" in T and "ni" in T:
            f["T"] = {k: (v[0], v[1], v[2], LQ) for k, v in T.items()}
    if n:
        U.log(f"대가: 결산월이 다른 회사 {n}곳 실적을 회사별 공시로 보충")


def lead_signals(f, Y, LQ):
    """AI에 넘길 미래 실적 선행 신호(SEC 숫자). 없으면 None."""
    Q = f.get("Q") or {}
    I = f.get("I") or {}

    def yoy(d, a, b):
        x, y = (d or {}).get(a), (d or {}).get(b)
        return round(x / y - 1, 4) if (x is not None and y and y > 0) else None
    n = next((k for k in (LQ, LQ - 1, LQ - 2) if k >= 1 and (Q.get("rev") or {}).get(f"{Y}-{k}") is not None), None)
    out = {}
    if n:
        out["q"] = f"{Y}Q{n}"
        out["q_rev"] = yoy(Q.get("rev"), f"{Y}-{n}", f"{Y-1}-{n}")
        out["q_ni"] = yoy(Q.get("ni"), f"{Y}-{n}", f"{Y-1}-{n}")
        out["q_oi"] = yoy(Q.get("oi"), f"{Y}-{n}", f"{Y-1}-{n}")
        prev = [yoy(Q.get("rev"), f"{Y}-{k}", f"{Y-1}-{k}") for k in range(1, n)]
        out["q_rev_prev"] = prev[-1] if prev else None
    for key in ("rpo", "dr", "inv", "ar"):
        out[key] = yoy(I.get(key), f"{Y}-{LQ}", f"{Y-1}-{LQ}")
    oi_now, _, y1, n1, _ = ttm_series(f, "oi", Y)
    rv_now, rv_prev, _, _, _ = ttm_series(f, "rev", Y)
    if oi_now is not None and rv_now:
        out["om"] = round(oi_now / rv_now, 4)
    A = f.get("A") or {}
    cfo = next((A.get("cfo", {}).get(str(y)) for y in (Y - 1, Y - 2) if A.get("cfo", {}).get(str(y)) is not None), None)
    ni = next((A.get("ni", {}).get(str(y)) for y in (Y - 1, Y - 2) if A.get("ni", {}).get(str(y)) is not None), None)
    out["cfo_ni"] = round(cfo / ni, 2) if (cfo is not None and ni and ni > 0) else None
    return {k: v for k, v in out.items() if v is not None}


def annual_list(f, key, years):
    A = (f.get("A") or {}).get(key) or {}
    return [A.get(str(y)) for y in years]


# ---------------------------------------------------------------- 현재 주가: Polygon(Massive) 무료 키, 전 종목 하루 종가 1회 요청
DAILY_FILE = U.os.path.join(U.ROOT, "prices_daily.json")


def tkey(t):
    return U.re.sub(r"[^A-Z0-9]", "", (t or "").upper())


_poly_last = [0.0]


def poly_grouped(ds, key):
    """해당 날짜의 미국 전 종목 종가. 성공: dict(빈 dict면 휴장일), 실패: None. 무료 키 분당 5회를 지키려고 12.5초 간격."""
    for host in ("api.polygon.io", "api.massive.com"):
        for attempt in range(2):
            wait = 12.5 - (time.time() - _poly_last[0])
            if wait > 0 and _poly_last[0]:
                time.sleep(wait)
            _poly_last[0] = time.time()
            try:
                r = U.WEB.get(f"https://{host}/v2/aggs/grouped/locale/us/market/stocks/{ds}",
                              params={"adjusted": "true", "apiKey": key}, timeout=60)
            except Exception as e:
                U.log(f"주가 요청 오류({host}): {e.__class__.__name__}")
                break
            if r.status_code == 429:
                continue
            if r.status_code in (401, 403):
                return "auth"
            if r.status_code != 200:
                break
            rows = (r.json() or {}).get("results") or []
            return {tkey(x.get("T")): x.get("c") for x in rows if x.get("T") and x.get("c")}
    return None


HIST_FILE = U.os.path.join(U.ROOT, "prices_monthly.json")


def month_targets(price_date):
    """최근 종가일 이전 12개 달의 마지막 평일(월말 종가). 달이 바뀔 때만 목록이 바뀌어 새 요청은 한 달에 1건."""
    from datetime import date
    y, m, _ = (int(x) for x in price_date.split("-"))
    out = []
    for k in range(1, 13):
        mm, yy = m - k + 1, y          # k=1 → 지난달 말일 = 이번 달 1일 하루 전
        while mm <= 0:
            mm += 12
            yy -= 1
        t = date(yy, mm, 1) - timedelta(days=1)
        while t.weekday() >= 5:
            t -= timedelta(days=1)
        out.append((k, t))
    return out


def load_monthly_history(price_date, keep_keys, budget=4):
    """1~12개월 전 종가를 날짜별로 저장(한 번 받은 날짜는 다시 받지 않음). 한 번 실행에 최대 budget번 요청."""
    key = U.os.environ.get("POLYGON_KEY", "").strip()
    hist = U.load_json(HIST_FILE, {})
    days, alias = hist.setdefault("days", {}), hist.setdefault("alias", {})
    if not key or not price_date:
        return hist
    calls = 0
    for k, t in month_targets(price_date):
        tag = t.strftime("%Y-%m-%d")
        if tag in alias and alias[tag] in days:
            continue
        cur = t
        while calls < budget:
            ds = cur.strftime("%Y-%m-%d")
            if ds in days:
                alias[tag] = ds
                break
            res = poly_grouped(ds, key)
            calls += 1
            if res == "auth" or res is None:
                calls = budget
                break
            if res:
                days[ds] = {k_: v for k_, v in res.items() if k_ in keep_keys}
                alias[tag] = ds
                break
            cur -= timedelta(days=1)                 # 휴장일 → 하루 앞
            while cur.weekday() >= 5:
                cur -= timedelta(days=1)
        if calls >= budget:
            break
    want = {t.strftime("%Y-%m-%d") for _, t in month_targets(price_date)}
    for tag in [t for t in alias if t not in want]:
        del alias[tag]                              # 12개월보다 오래된 달은 정리
    used = set(alias.values())
    for ds in [d for d in days if d not in used]:
        del days[ds]
    U.save_json(HIST_FILE, hist)
    got = sum(1 for k, t in month_targets(price_date) if alias.get(t.strftime("%Y-%m-%d")) in days)
    U.log(f"월말 종가 이력: 12개월 중 {got}개월 확보 (이번 요청 {calls}건)")
    return hist


def daily_momentum(tk, now_px, price_date, hist):
    """최근 종가 기준 수익률: 3·6·12개 달 전 월말 대비, '약 200일 평균가 위'는 최근 10개 월말 종가 평균과 비교."""
    days, alias = hist.get("days", {}), hist.get("alias", {})
    k_ = tkey(tk)
    px = {}
    for k, t in month_targets(price_date):
        ds = alias.get(t.strftime("%Y-%m-%d"))
        v = (days.get(ds) or {}).get(k_) if ds else None
        if v:
            px[k] = v
    out = {}
    for name, k in (("r3", 3), ("r6", 6), ("r12", 12)):
        if px.get(k):
            out[name] = round(now_px / px[k] - 1, 4)
    ten = [px[k] for k in range(1, 11) if px.get(k)]
    if len(ten) >= 8:
        out["above"] = now_px > (sum(ten) + now_px) / (len(ten) + 1)
    return out


def load_daily_prices():
    """POLYGON_KEY(깃허브 비밀값)가 있으면 가장 최근 거래일의 미국 전 종목 종가를 받습니다. 없으면 빈 값."""
    cached = U.load_json(DAILY_FILE, {})
    key = U.os.environ.get("POLYGON_KEY", "").strip()
    if not key:
        return cached if cached.get("px") else {}
    have = cached.get("date", "")
    day = NOW.date()
    tries = 0
    for back in range(0, 8):
        d = day - timedelta(days=back)
        if d.weekday() >= 5:
            continue
        ds = d.strftime("%Y-%m-%d")
        if ds <= have or tries >= 3:
            break
        tries += 1
        res = poly_grouped(ds, key)
        if res == "auth":
            U.log("현재 주가: 키가 맞지 않거나 권한 없음")
            return cached if cached.get("px") else {}
        if res:
            cached = {"date": ds, "px": res, "got": NOW.strftime("%Y-%m-%d %H:%M UTC")}
            U.save_json(DAILY_FILE, cached)
            U.log(f"현재 주가: {ds} 종가 {len(res)}개 종목")
            break
    return cached if cached.get("px") else {}


# ---------------------------------------------------------------- 13F 분기말 주가 이력 (공식 자료)
Q13_FILE = U.os.path.join(U.ROOT, "prices13f.json")   # 기관별 지난 13F 분기말 주가(공시번호 _accs 로 한 번만 읽음)


def load_13f_prices(f13):
    """최근 5개 분기말 주가(13F 평가액 ÷ 주식수). 지난 분기들은 한 번만 읽어 저장합니다."""
    store = U.load_json(Q13_FILE, {})
    cur = {h["c"]: h["v"] / h["s"] for h in f13["holdings"] if h["s"]}
    prv = {h["c"]: h["pv"] / h["ps"] for h in f13["holdings"] + f13["exits"] if h["ps"]}
    lp, pp = f13["latest"].get("period"), f13["prev"].get("period")
    store[lp], store[pp] = {k: round(v, 4) for k, v in cur.items()}, {k: round(v, 4) for k, v in prv.items()}
    skip = set()
    for fl in f13.get("filers") or []:
        skip.add(fl["latest"].get("acc")); skip.add(fl["prev"].get("acc"))
    for p in list(store):                  # 예전 형식(다른 기관) 기록은 버림
        if p not in (lp, pp) and not (isinstance(store[p], dict) and "_accs" in store[p]):
            del store[p]
    periods = [lp, pp]
    t0 = time.time()
    for fl in U.FILERS:
        lst = [f for f in U.list_filings("13F-HR", max_pages=1, cik=fl["cik"]) if f.get("filing-type") == "13F-HR"]
        got = 2
        for f in lst:
            if got >= 5 or time.time() - t0 > 240:
                break
            acc = f["accession-number"]
            if acc in skip:
                continue
            known = next((p for p, v in store.items() if isinstance(v, dict) and acc in v.get("_accs", [])), None)
            if known:
                periods.append(known); got += 1
                continue
            try:
                q = U.parse_13f(acc, fl["cik"])
            except Exception as e:
                U.log(f"대가: 지난 13F 읽기 실패 {acc}: {e}")
                continue
            if not q["period"] or q["period"] in (lp, pp):
                continue
            d = store.setdefault(q["period"], {"_accs": []})
            for c, x in q["rows"].items():
                if x["s"]:
                    d.setdefault(c, round(x["v"] / x["s"], 4))
            d["_accs"].append(acc)
            periods.append(q["period"]); got += 1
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
    try:
        fix_offcal(fund, [r["cik"] for r in rows], cache, *last_quarter_end())
    except Exception as e:
        U.log(f"대가: 결산월 보충 실패 {e}")
    try:
        daily = load_daily_prices()
    except Exception as e:
        U.log(f"현재 주가 실패: {e}")
        daily = {}
    dpx, ddate = daily.get("px", {}), daily.get("date")
    mhist = {}
    if dpx:
        try:
            mhist = load_monthly_history(ddate, {tkey(r["h"]["tk"]) for r in rows})
        except Exception as e:
            U.log(f"월말 종가 이력 실패: {e}")
    try:
        qhist, qperiods = load_13f_prices(f13)
    except Exception as e:
        U.log(f"대가: 13F 주가 이력 실패 {e}")
        qhist, qperiods = [], []
    years = [meta.get("Y", NOW.year) - 4, meta.get("Y", NOW.year) - 1]

    items = []
    for r in rows:
        h, f = r["h"], fund.get(r["cik"], {})
        Y = meta.get("Y", NOW.year)
        rev_last, rev_prev, ry, rn, lab = ttm_series(f, "rev", Y)
        ni_last, ni_prev, ny, nn, _ = ttm_series(f, "ni", Y)
        oi_last, _, _, _, _ = ttm_series(f, "oi", Y)
        eps_last, _, _, _, _ = ttm_series(f, "eps", Y)
        ann_years = list(range(Y - 5, Y))
        rev_a, ni_a, eps_a = annual_list(f, "rev", ann_years), annual_list(f, "ni", ann_years), annual_list(f, "eps", ann_years)
        eq = f.get("eq")
        if ni_last is None or rev_last is None or eq is None:
            continue
        # 현재 시가총액: 13F 시총 × (오늘 주가 / 분기말 주가)
        p13 = h["v"] / h["s"] if h["s"] else None
        pr = {}
        mc = h["mc"] * 1e6
        price_src = "13F"
        now_px = dpx.get(tkey(h["tk"]))
        if now_px and p13:
            ratio = now_px / p13
            if 0.2 < ratio < 5:          # 그 밖이면 주식분할 등으로 보고 쓰지 않음
                mc *= ratio              # 시가총액·PER·PBR 등을 현재 주가로
                price_src = "daily"
            else:
                now_px = None
        cfo_a = annual_list(f, "cfo", ann_years)
        capex_a = annual_list(f, "capex", ann_years)
        cfo = next((x for x in reversed(cfo_a) if x is not None), None)
        capex = next((x for x in reversed(capex_a) if x is not None), None) or 0
        fcf = (cfo - capex) if cfo is not None else None
        ltd_known = f.get("ltd") is not None
        ltd, cash = f.get("ltd") or 0, f.get("cash") or 0
        ca, cl, liab, ppe = f.get("ca"), f.get("cl"), f.get("liab"), f.get("ppe")
        fin = r["sec"] in FIN_SECTORS
        pos_years = [x for x in ni_a[-4:] if x is not None] + [ni_last]
        # 3년 성장률: 3~4년 전 연간 → 최근 4개 분기(TTM), 기간은 분기 수만큼 보정
        span_extra = (rn / 4) if (rn and rn < 4 and ry == Y) else 0

        def g3(series, cur):
            if cur is None or cur <= 0:
                return None
            for back, v in ((4, series[-4]), (3, series[-3])):
                if v is not None and v > 0:
                    yrs = (back - 1) + span_extra if ry == Y else back - 1
                    return cagr(v, cur, yrs) if yrs > 0 else None
            return None
        rev_a2 = rev_a[-2] if len(rev_a) >= 2 else None    # 1년 전 성장률 계산용(2년 전 연간)
        rev_a3 = rev_a[-3] if len(rev_a) >= 3 else None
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
            "rg1": (rev_last / rev_prev - 1) if (rev_prev and rev_prev > 0) else None,
            "rg0": (rev_a2 / rev_a3 - 1) if (rev_a2 and rev_a3 and rev_a3 > 0) else None,
            "eg3": g3(eps_a, eps_last) if g3(eps_a, eps_last) is not None else g3(ni_a, ni_last),
            "eg1": (ni_last / ni_prev - 1) if (ni_prev and ni_prev > 0) else None,
            "steady": len(pos_years) >= 3 and all(x > 0 for x in pos_years),
            "ey": oi_last / (mc + ltd - cash) if (oi_last is not None and mc + ltd - cash > 0) else None,
            "netcash": (cash - ltd) / mc if ltd_known else None,
            "r6": pr.get("r6"), "r12": pr.get("r12"), "r3": pr.get("r3"),
            "above200": None,
            "graham": math.sqrt(22.5 * ni_last * eq) / mc if (ni_last > 0 and eq > 0) else None,
        }
        m["p13"], m["now"] = p13, now_px if price_src == "daily" else None
        m["chg"] = (now_px / p13 - 1) if (m["now"] and p13) else None
        m["trend"] = "13F"
        dm = daily_momentum(h["tk"], m["now"], ddate, mhist) if (m["now"] and mhist) else {}
        if dm.get("r12") is not None and dm.get("above") is not None:
            m["r3"], m["r6"], m["r12"], m["above200"] = dm.get("r3"), dm.get("r6"), dm["r12"], dm["above"]
            m["trend"] = "daily"                               # 최근 종가까지 이어진 추세
        elif qhist:
            qm = q_momentum(h["c"], qhist)                    # 아니면 13F 분기말 가격으로
            m["r3"], m["r6"], m["r12"] = qm.get("r3"), qm.get("r6"), qm.get("r12")
            m["above200"] = qm.get("above")
        if ca is not None and cl is not None and ppe is not None and (max(ca - cl, 0) + ppe) > 0:
            cap_base = max(ca - cl, 0) + ppe       # 그린블랫 원래 정의: 순운전자본 + 순유형자산
        else:
            cap_base = eq + ltd - cash             # 자료가 없으면 투하자본으로 대신
        m["roc"] = oi_last / cap_base if (oi_last is not None and cap_base > 0) else None
        m["peg"] = (m["pe"] / (m["eg3"] * 100)) if (m["pe"] and m["eg3"] and m["eg3"] > 0) else None
        items.append({"h": h, "sec": r["sec"], "fin": fin, "m": m, "mc": mc, "ps": price_src, "fp": lab, "cik": r["cik"],
                      "ld": lead_signals(f, Y, meta.get("LQ", 3))})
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
                sc = min(100, sc + 3)            # 큰손(버크셔·듀케인) 자금 유입
            S["d"] = round(sc, 1)
            mo = m["r12"] if m["r12"] is not None else m["r6"] if m["r6"] is not None else m["r3"]
            lab = ("1년" if m["r12"] is not None else "6개월" if m["r6"] is not None else "3개월") + \
                (f"(~{int(ddate[5:7])}/{int(ddate[8:])})" if m["trend"] == "daily" else "(13F 분기말)")
            why["d"] = (f"주가 {lab} {mo*100:+.0f}%" if mo is not None else "주가 -") + \
                ((" · 약 200일 평균가 위" if m["trend"] == "daily" else " · 1년 평균가 위") if m["above200"] else
                 (" · 약 200일 평균가 아래" if m["trend"] == "daily" else " · 1년 평균가 아래") if m["above200"] is False else "") + \
                f" · 매출 성장 {m['rg1']*100:.0f}%" + \
                (" (가속)" if (m["rg0"] is not None and m["rg1"] > m["rg0"]) else "")
        it["S"], it["why"] = S, why
        vals = list(S.values())
        # 종합 = 가치 4명(버핏·그레이엄·린치·그린블랫) 평균 50% + 드러켄밀러(추세) 50%
        #  · 가치 4명 중 3명 이상이 평가할 수 있고(빠진 사람은 0점), 드러켄밀러 점수가 있어야 함
        vk = [S[k] for k in ("b", "g", "l", "gr") if k in S]
        nvk = 3 if it["fin"] else 4          # 금융·부동산·유틸리티는 그린블랫 해당없음 → 3명 평균
        it["val"] = round(sum(vk) / nvk, 1) if len(vk) >= nvk - 1 else None
        it["total"] = round(it["val"] * 0.5 + S["d"] * 0.5, 1) if (it["val"] is not None and "d" in S) else None
        it["agree"] = sum(1 for v in vals if v >= 60)

    def pack(it, key=None):
        h, m = it["h"], it["m"]
        r = lambda x, k=3: None if x is None else round(x, k)
        return {"tk": h["tk"], "n": h["n"], "c": h["c"], "sec": it["sec"], "mc": round(it["mc"] / 1e6),
                "S": it["S"], "why": it["why"], "t": it.get("total"), "va": it.get("val"), "ag": it["agree"], "ps": it["ps"],
                "fp": it.get("fp"),
                "m": {"roe": r(m["roe"]), "pe": r(m["pe"], 1), "pb": r(m["pb"], 2), "peg": r(m["peg"], 2),
                      "eg3": r(m["eg3"]), "rg1": r(m["rg1"]), "mom": r(m["r12"] if m["r12"] is not None else m["r6"] if m["r6"] is not None else m["r3"])},
                "ms": h.get("st"), "tv": h.get("tv", 0),
                "px": {"b": r(m["p13"], 2), "now": r(m["now"], 2), "chg": r(m["chg"], 4)}, "tr": m["trend"],
                "ld": it.get("ld") or {}}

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
    snap["px"] = {x["tk"]: (x["px"]["now"] or x["px"]["b"]) for x in top + [y for v in by.values() for y in v]}
    snap["pxd"] = ddate if dpx else f13["latest"].get("period")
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
                pick_px = (prev.get("px") or {}).get(tk)
                cur_px = (it["m"]["now"] or it["m"]["p13"]) if it else None
                review.append({
                    "tk": tk, "n": it["h"]["n"] if it else "", "was": was, "v": v,
                    "pp": pick_px, "cp": cur_px, "pd": prev.get("pxd"),
                    "pc": round(cur_px / pick_px - 1, 4) if (pick_px and cur_px) else None,
                    "S": it["S"] if it else {}, "t": it.get("total") if it else None, "va": it.get("val") if it else None,
                    "rank": it.get("rank") if it else None,
                    "all": verdict_total(it),
                    "out": None if it else "분석 대상에서 빠짐(시총 10억 달러 미만·자료 없음 등)",
                })
            review.sort(key=lambda x: (min(x["was"].values()), x["tk"]))
        changed = (not prev) or prev.get("top") != snap["top"] or prev.get("by") != snap["by"] \
            or prev.get("date", "")[:10] != snap["date"][:10]
        if changed:
            hist.append(snap)
            del hist[:-30]
    n_daily = sum(1 for it in items if it["ps"] == "daily")
    n_trend = sum(1 for it in items if it["m"].get("trend") == "daily")
    return {"asOf": NOW.strftime("%Y-%m-%d %H:%M UTC"), "universe": len(items), "dailyPrice": n_daily,
            "priceDate": ddate if dpx else None, "baseDate": f13["latest"].get("period"), "dailyTrend": n_trend,
            "fundChecked": meta.get("checked"), "fundFull": meta.get("day"),
            "years": years, "q13": qperiods, "top": top, "by": by, "review": review, "prevDate": prev_date}


def verdict_total(it):
    """종합(가치 50% + 추세 50%) 관점: 60점 이상 매수, 40~60 관망, 40 미만·평가 불가는 매도."""
    if it is None:
        return "na"
    t = it.get("total")
    if t is None:
        return "sell"
    return "buy" if t >= 60 else "hold" if t >= 40 else "sell"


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
