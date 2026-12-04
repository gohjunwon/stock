# -*- coding: utf-8 -*-
"""
버크셔·듀케인 매매 추적 - 자료 수집 스크립트 (AI 사용 없음)

자료 출처
  1) SEC 13F-HR  : 분기마다 내는 보유 종목 전체 목록 → 직전 분기와 비교해 신규/확대/축소/전량매도 계산
  2) SEC 13G/13D : 한 종목 지분 5% 이상 대량보유 신고(수시) → 최근 2달치
  3) 뉴스         : 구글 뉴스 RSS(영어·한국어)에서 '버크셔(버핏)·듀케인(드러켄밀러)이 지분을 사고/팔았다'는 기사 → 최근 2달치
결과는 data.json, 실행 기록은 status.json 에 씁니다.
"""
import io
import json
import os
import re
import sys
import time
import zipfile
import traceback
import html as htmllib
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from urllib.parse import quote_plus

import requests

ROOT = os.path.dirname(os.path.abspath(__file__))
DATA_FILE = os.path.join(ROOT, "data.json")
STATUS_FILE = os.path.join(ROOT, "status.json")
CACHE_FILE = os.path.join(ROOT, "cache.json")
CUSIP_FILE = os.path.join(ROOT, "cusip_map.json")

# 추적 기관: 회사(본인) 자기 돈으로만 투자하는 두 곳 — 고객 돈이 섞인 증권사·운용사가 아님
FILERS = [
    {"k": "B", "cik": "1067983", "n": "버크셔 해서웨이", "en": "Berkshire Hathaway", "who": "워런 버핏"},
    {"k": "D", "cik": "1536411", "n": "듀케인 패밀리 오피스", "en": "Duquesne Family Office", "who": "스탠리 드러켄밀러"},
]
FILER_CIKS = {f["cik"] for f in FILERS}
FILER_BY_CIK = {f["cik"]: f for f in FILERS}
MS_CIK = FILERS[0]["cik"]   # (예전 이름 유지) cik를 따로 주지 않을 때의 기본값
WINDOW_DAYS = 60        # 화면에 합산해서 보여줄 기간(최근 2달)
FETCH_DAYS = 150        # 13G 이전 지분율 비교용으로 조금 더 길게 받아 둠
SCHEMA = 4  # data.json 형식 번호 (3: 버크셔+듀케인, 4: 천 달러 단위 보정)

UA = os.environ.get("SEC_UA", "").strip() or "BD_Holdings_Tracker admin@bd-holdings-tracker.io"
SEC = requests.Session()
SEC.headers.update({"User-Agent": UA, "Accept-Encoding": "gzip, deflate"})
WEB = requests.Session()
WEB.headers.update({"User-Agent": "Mozilla/5.0 (compatible; MS-Tracker/1.0)"})

NOW = datetime.now(timezone.utc)
LOG = []


def log(msg):
    line = f"[{datetime.now(timezone.utc).strftime('%H:%M:%S')}] {msg}"
    print(line, flush=True)
    LOG.append(line)


def load_json(path, default):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def save_json(path, obj, compact=True):
    with open(path, "w", encoding="utf-8") as f:
        if compact:
            json.dump(obj, f, ensure_ascii=False, separators=(",", ":"))
        else:
            json.dump(obj, f, ensure_ascii=False, indent=1)


_last = [0.0]


def sec_get(url, tries=4, timeout=120):
    """SEC는 초당 10회 이하로 요청해야 합니다."""
    for i in range(tries):
        wait = 0.15 - (time.time() - _last[0])
        if wait > 0:
            time.sleep(wait)
        _last[0] = time.time()
        try:
            r = SEC.get(url, timeout=timeout)
            if r.status_code == 200:
                return r
            if r.status_code in (403, 429, 500, 502, 503):
                time.sleep(2 + i * 3)
                continue
            log(f"SEC {r.status_code}: {url}")
            return None
        except Exception as e:
            log(f"SEC 오류 {e.__class__.__name__}: {url}")
            time.sleep(2 + i * 3)
    return None


# ---------------------------------------------------------------- SEC 공시 목록
def list_filings(form_prefix, max_pages=6, cik=None):
    """EDGAR 회사 공시 목록(Atom). form_prefix로 시작하는 양식(정정 포함)을 최신순으로."""
    out = []
    for page in range(max_pages):
        url = ("https://www.sec.gov/cgi-bin/browse-edgar?action=getcompany"
               f"&CIK={cik or MS_CIK}&type={quote_plus(form_prefix)}&dateb=&owner=include"
               f"&start={page * 100}&count=100&output=atom")
        r = sec_get(url)
        if r is None:
            break
        try:
            root = ET.fromstring(r.content)
        except ET.ParseError:
            break
        entries = [e for e in root.iter() if e.tag.endswith("entry")]
        if not entries:
            break
        stop = False
        for e in entries:
            d = {}
            for c in e.iter():
                t = c.tag.split("}")[-1]
                if t in ("accession-number", "filing-date", "filing-type", "filing-href") and c.text:
                    d[t] = c.text.strip()
            if "accession-number" not in d:
                continue
            out.append(d)
            if d.get("filing-date", "9999") < (NOW - timedelta(days=FETCH_DAYS)).strftime("%Y-%m-%d") and not form_prefix.startswith("13F"):
                stop = True
        if stop or len(entries) < 100:
            break
    return out


def filing_txt_url(acc, cik=None):
    return f"https://www.sec.gov/Archives/edgar/data/{cik or MS_CIK}/{acc.replace('-', '')}/{acc}.txt"


def filing_index_url(acc, cik=None):
    return f"https://www.sec.gov/Archives/edgar/data/{cik or MS_CIK}/{acc.replace('-', '')}/{acc}-index.htm"


def parse_header(txt):
    """전체 제출 파일 앞부분(SEC-HEADER)에서 기간·제출자·대상회사를 읽습니다."""
    head = txt[:20000]
    info = {}
    m = re.search(r"CONFORMED PERIOD OF REPORT:\s*(\d{8})", head)
    if m:
        p = m.group(1)
        info["period"] = f"{p[:4]}-{p[4:6]}-{p[6:]}"
    m = re.search(r"FILED AS OF DATE:\s*(\d{8})", head)
    if m:
        p = m.group(1)
        info["filed"] = f"{p[:4]}-{p[4:6]}-{p[6:]}"

    for key, label in (("subject", "SUBJECT COMPANY"), ("filer", "FILED BY")):
        m = re.search(label + r":\s*\n(.*?)(?=\n\S|\Z)", head, re.S)
        seg = m.group(1) if m else ""
        n = re.search(r"COMPANY CONFORMED NAME:\s*(.+)", seg)
        c = re.search(r"CENTRAL INDEX KEY:\s*(\d+)", seg)
        info[key + "Name"] = n.group(1).strip() if n else ""
        info[key + "Cik"] = str(int(c.group(1))) if c else ""
    return info


# ---------------------------------------------------------------- 13F
def parse_13f(acc, cik=None):
    r = sec_get(filing_txt_url(acc, cik), timeout=600)
    if r is None:
        raise RuntimeError(f"13F 파일을 받지 못함: {acc}")
    txt = r.content
    head = parse_header(txt[:20000].decode("latin-1"))
    # 정보표(informationTable)가 들어 있는 <XML> 덩어리 찾기
    table = None
    for m in re.finditer(rb"<XML>(.*?)</XML>", txt, re.S | re.I):
        chunk = m.group(1)
        if b"informationTable" in chunk[:5000] or b"infoTable" in chunk[:20000]:
            table = chunk.strip()
            break
    if table is None:
        raise RuntimeError(f"13F 정보표를 찾지 못함: {acc}")
    filed = head.get("filed", "")
    rows = {}
    total = 0.0
    count = 0
    for ev, el in ET.iterparse(io.BytesIO(table), events=("end",)):
        if el.tag.split("}")[-1] != "infoTable":
            continue
        d = {}
        for c in el.iter():
            t = c.tag.split("}")[-1]
            if c.text and c.text.strip():
                d[t] = c.text.strip()
        el.clear()
        count += 1
        if d.get("putCall"):          # 옵션(풋·콜)은 실제 주식 보유가 아니므로 제외
            continue
        if d.get("sshPrnamtType", "SH").upper() != "SH":   # 채권(PRN) 제외
            continue
        cusip = d.get("cusip", "").upper()
        if not cusip:
            continue
        try:
            val = float(d.get("value", "0").replace(",", ""))
            sh = float(d.get("sshPrnamt", "0").replace(",", ""))
        except ValueError:
            continue
        if filed and filed < "2023-01-03":
            val *= 1000
        x = rows.get(cusip)
        if x is None:
            rows[cusip] = x = {"name": d.get("nameOfIssuer", ""), "cls": d.get("titleOfClass", ""), "v": 0.0, "s": 0.0}
        x["v"] += val
        x["s"] += sh
        total += val
    # 일부 기관(듀케인 등)은 규정이 바뀐 뒤에도 금액을 '천 달러' 단위로 적습니다 → 주당 가격 중앙값이 2달러 미만이면 1000배
    pxs = sorted(x["v"] / x["s"] for x in rows.values() if x["s"] > 0 and x["v"] > 0)
    if pxs and pxs[len(pxs) // 2] < 2:
        for x in rows.values():
            x["v"] *= 1000
        total *= 1000
        log(f"13F {acc}: 금액이 천 달러 단위로 보여 1000배로 맞춤")
    log(f"13F {acc}: 행 {count}개 → 종목 {len(rows)}개, 합계 ${total/1e9:,.1f}B")
    return {"acc": acc, "cik": cik or MS_CIK, "period": head.get("period", ""), "filed": filed, "rows": rows, "total": total}


def _st(s, ps):
    if s <= 0:
        return "exit" if ps > 0 else "hold"
    if ps <= 0:
        return "new"
    if s > ps * 1.0005:
        return "add"
    if s < ps * 0.9995:
        return "cut"
    return "hold"


def _info(q):
    return {"acc": q["acc"], "period": q["period"], "filed": q["filed"], "total": round(q["total"]),
            "count": len(q["rows"]), "url": filing_index_url(q["acc"], q["cik"])}


def build_13f(cache):
    """두 기관(버크셔·듀케인) 각각 최신 13F와 직전 13F를 비교한 뒤 종목별로 합칩니다.
    비중(w)은 두 기관 포트폴리오 비중의 평균 → 금액이 훨씬 큰 버크셔가 화면을 독차지하지 않도록."""
    per = []
    for f in FILERS:
        lst = list_filings("13F-HR", max_pages=1, cik=f["cik"])
        originals = [x for x in lst if x.get("filing-type") == "13F-HR"]
        if len(originals) < 2:
            raise RuntimeError(f"{f['n']} 13F-HR 공시를 2개 이상 찾지 못함")
        per.append((f, originals))
    key = "|".join(o[0]["accession-number"] + "," + o[1]["accession-number"] for _, o in per)
    old = load_json(DATA_FILE, {})
    if old.get("schema") == SCHEMA and old.get("f13", {}).get("key") == key and "--force" not in sys.argv:
        log("13F: 새 분기 공시 없음 → 기존 계산 재사용")
        return old["f13"], False
    parts = []
    for f, originals in per:
        a = parse_13f(originals[0]["accession-number"], f["cik"])
        b = parse_13f(originals[1]["accession-number"], f["cik"])
        if a["period"] and a["period"] == b["period"] and len(originals) > 2:
            b = parse_13f(originals[2]["accession-number"], f["cik"])
        parts.append((f, a, b))
    n = len(parts)
    allc = []
    for _, a, b in parts:
        allc.extend(a["rows"].keys())
        allc.extend(b["rows"].keys())
    holdings, exits = [], []
    for cu in dict.fromkeys(allc):
        by, name, cls = {}, "", ""
        S = V = PS = PV = W = PW = DTV = 0.0
        for f, a, b in parts:
            x, y = a["rows"].get(cu), b["rows"].get(cu)
            if not x and not y:
                continue
            s_, v_ = (x["s"], x["v"]) if x else (0.0, 0.0)
            ps_, pv_ = (y["s"], y["v"]) if y else (0.0, 0.0)
            if s_ <= 0 and ps_ <= 0:
                continue
            fw = v_ / (a["total"] or 1) * 100
            fpw = pv_ / (b["total"] or 1) * 100
            st = _st(s_, ps_)
            by[f["k"]] = {"st": st, "s": round(s_), "ps": round(ps_), "w": round(fw, 4), "pw": round(fpw, 4)}
            S += s_; V += v_; PS += ps_; PV += pv_
            W += fw / n; PW += fpw / n
            px = v_ / s_ if s_ else (pv_ / ps_ if ps_ else 0)
            DTV += (s_ - ps_) * px
            name = name or (x or y)["name"]
            cls = cls or (x or y)["cls"]
        if not by:
            continue
        sts = {v["st"] for v in by.values()}
        if S <= 0:
            st = "exit"
        elif len(sts) == 1:
            st = sts.pop()
        elif PS <= 0:
            st = "new"
        else:
            moved = sts - {"hold"}
            if moved <= {"new", "add"}:
                st = "add"
            elif moved <= {"cut", "exit"}:
                st = "cut"
            else:                               # 한 곳은 사고 한 곳은 팔면 금액이 큰 쪽
                st = "add" if DTV > 0 else "cut" if DTV < 0 else "hold"
        rec = {"c": cu, "n": name, "s": round(S), "v": round(V), "w": round(W, 5), "ps": round(PS), "pv": round(PV),
               "pw": round(PW, 5), "st": st, "cl": cls[:20], "by": by}
        (exits if st == "exit" else holdings).append(rec)
    holdings.sort(key=lambda h: -h["w"])
    exits.sort(key=lambda h: -h["pw"])
    filers = [{"k": f["k"], "n": f["n"], "en": f["en"], "who": f["who"], "cik": f["cik"],
               "latest": _info(a), "prev": _info(b)} for f, a, b in parts]
    la = [x["latest"] for x in filers]
    pr = [x["prev"] for x in filers]
    f13 = {
        "key": key,
        "filers": filers,
        "latest": {"acc": "|".join(x["acc"] for x in la), "period": max(x["period"] for x in la),
                   "filed": max(x["filed"] for x in la), "total": sum(x["total"] for x in la),
                   "count": len(holdings), "url": la[0]["url"]},
        "prev": {"acc": "|".join(x["acc"] for x in pr), "period": max(x["period"] for x in pr),
                 "filed": max(x["filed"] for x in pr), "total": sum(x["total"] for x in pr),
                 "count": sum(x["count"] for x in pr), "url": pr[0]["url"]},
        "holdings": holdings,
        "exits": exits,
    }
    log("13F 합침: " + ", ".join(f"{x['n']} {x['latest']['period']} {x['latest']['count']}종목" for x in filers)
        + f" → 보유 {len(holdings)}, 전량매도 {len(exits)}")
    return f13, True


# ---------------------------------------------------------------- 13G / 13D
def parse_13g_text(txt):
    """새 XML 양식과 예전 텍스트/HTML 양식 모두에서 CUSIP·지분율·주식수를 뽑습니다."""
    res = {"cusip": "", "pct": None, "shares": None, "issuer": ""}
    # XML(2024-12 이후 양식)
    for m in re.finditer(r"<XML>(.*?)</XML>", txt, re.S | re.I):
        chunk = m.group(1).strip()
        try:
            root = ET.fromstring(chunk.encode("utf-8", "ignore"))
        except ET.ParseError:
            continue
        pcts, shs = [], []
        for el in root.iter():
            t = el.tag.split("}")[-1].lower()
            v = (el.text or "").strip()
            if not v:
                continue
            if "cusip" in t and not res["cusip"]:
                res["cusip"] = re.sub(r"[^0-9A-Z]", "", v.upper())[:9]
            elif t in ("issuername",) and not res["issuer"]:
                res["issuer"] = v
            elif "percent" in t:
                try:
                    pcts.append(float(v.replace("%", "").replace(",", "")))
                except ValueError:
                    pass
            elif "aggregate" in t and ("amount" in t or "number" in t or "owned" in t):
                try:
                    shs.append(float(v.replace(",", "")))
                except ValueError:
                    pass
        if pcts:
            res["pct"] = max(pcts)
        if shs:
            res["shares"] = max(shs)
        if res["cusip"] or res["pct"] is not None:
            return res
    # 예전 텍스트/HTML 양식
    plain = htmllib.unescape(re.sub(r"<[^>]+>", " ", txt))
    plain = re.sub(r"\s+", " ", plain)
    m = re.search(r"CUSIP\s*(?:No\.?|Number|#)?\s*[:.]?\s*((?:[0-9A-Z]\s?){9})", plain, re.I)
    if m:
        res["cusip"] = m.group(1).replace(" ", "").upper()[:9]
    m = re.search(r"Percent of class represented by amount in Row \(?9\)?\s*[:.]?\s*([\d.]+)\s*%", plain, re.I) \
        or re.search(r"Percent of Class[^0-9]{0,120}?([\d.]+)\s*%", plain, re.I)
    if m:
        try:
            res["pct"] = float(m.group(1))
        except ValueError:
            pass
    m = re.search(r"Aggregate Amount Beneficially Owned by Each Reporting Person\s*[:.]?\s*([\d,]+)", plain, re.I)
    if m:
        try:
            res["shares"] = float(m.group(1).replace(",", ""))
        except ValueError:
            pass
    return res


def build_13g(cache):
    seen = cache.setdefault("g", {})
    lst = []
    for fl in FILERS:
        for p in ("SC 13G", "SC 13D", "SCHEDULE 13G", "SCHEDULE 13D"):
            got = list_filings(p, max_pages=2, cik=fl["cik"])
            for g in got:
                g["_cik"] = fl["cik"]
            log(f"{fl['n']} {p}: 목록 {len(got)}건")
            lst.extend(got)
    cutoff = (NOW - timedelta(days=FETCH_DAYS)).strftime("%Y-%m-%d")
    new = 0
    for f in lst:
        acc = f["accession-number"]
        if acc in seen or f.get("filing-date", "") < cutoff:
            continue
        fc = f.get("_cik", MS_CIK)
        r = sec_get(filing_txt_url(acc, fc))
        if r is None:
            continue
        txt = r.content.decode("utf-8", "ignore")
        head = parse_header(txt)
        rec = {"date": f.get("filing-date", head.get("filed", "")), "form": f.get("filing-type", ""),
               "url": f.get("filing-href", filing_index_url(acc, fc)), "by": FILER_BY_CIK[fc]["k"]}
        if head.get("subjectCik") in FILER_CIKS or head.get("filerCik") not in ("", fc):
            rec["skip"] = 1                 # 기관 자신이 대상인 공시(다른 회사가 버크셔 주식 보유 등) 제외
        else:
            p = parse_13g_text(txt)
            rec.update({"issuer": head.get("subjectName") or p["issuer"], "cik": head.get("subjectCik", ""),
                        "cusip": p["cusip"], "pct": p["pct"], "shares": p["shares"]})
        seen[acc] = rec
        new += 1
    # 오래된 기록 정리
    for acc in [a for a, r in seen.items() if r.get("date", "") < cutoff]:
        del seen[acc]
    log(f"13G/13D: 새로 읽은 공시 {new}건, 보관 {len(seen)}건")

    # 같은 종목의 직전 지분율과 비교해 매수/매도 판단
    by = {}
    for acc, r in seen.items():
        if r.get("skip"):
            continue
        k = (r.get("by", ""), r.get("cusip") or r.get("cik") or r.get("issuer"))
        by.setdefault(k, []).append((r["date"], acc, r))
    events = []
    wcut = (NOW - timedelta(days=WINDOW_DAYS)).strftime("%Y-%m-%d")
    for k, arr in by.items():
        arr.sort()
        prev_pct = None
        for date, acc, r in arr:
            pct = r.get("pct")
            amend = "/A" in r["form"]
            if not amend:
                act, txt = "buy", "5% 이상 신규 보유 신고"
            elif pct is not None and pct < 5:
                act, txt = "sell", "5% 미만으로 줄임"
            elif pct is not None and prev_pct is not None and pct > prev_pct + 0.05:
                act, txt = "buy", f"지분 확대 ({prev_pct:.2f}% → {pct:.2f}%)"
            elif pct is not None and prev_pct is not None and pct < prev_pct - 0.05:
                act, txt = "sell", f"지분 축소 ({prev_pct:.2f}% → {pct:.2f}%)"
            else:
                act, txt = "info", "지분 변동 보고(정정)"
            if pct is not None:
                prev_pct = pct
            if date >= wcut:
                events.append({"d": date, "src": "13D" if "13D" in r["form"] else "13G", "form": r["form"],
                               "by": r.get("by", ""),
                               "act": act, "c": r.get("cusip", ""), "n": r.get("issuer", ""),
                               "pct": pct, "sh": r.get("shares"), "t": txt, "u": r["url"]})
    events.extend(build_form4(cache))
    events.sort(key=lambda e: e["d"], reverse=True)
    return events


def build_form4(cache):
    """Form 4: 회사 지분 10% 이상 주주가 사고팔면 2영업일 안에 내는 신고(버크셔의 옥시덴탈·시리우스XM 등).
    장내 매수(P)·매도(S)만 셉니다. 최근 2달치."""
    if cache.get("f4v") != 3:              # 읽는 방식이 바뀌면 다시 읽음
        cache["f4"], cache["f4v"] = {}, 3
    seen = cache.setdefault("f4", {})
    cutoff = (NOW - timedelta(days=WINDOW_DAYS)).strftime("%Y-%m-%d")
    new = 0
    for fl in FILERS:
        got = list_filings("4", max_pages=2, cik=fl["cik"])
        got = [g for g in got if g.get("filing-type") in ("4", "4/A") and g.get("filing-date", "") >= cutoff]
        log(f"{fl['n']} Form 4: 최근 2달 {len(got)}건")
        for f in got[:80]:
            acc = f["accession-number"]
            if acc in seen:
                continue
            r = sec_get(filing_txt_url(acc, fl["cik"]))
            if r is None:
                continue
            rec = {"d": f["filing-date"], "u": f.get("filing-href", filing_index_url(acc, fl["cik"])),
                   "by": fl["k"], "form": f.get("filing-type", "4")}
            try:
                m = re.search(rb"<ownershipDocument>.*?</ownershipDocument>", r.content, re.S)
                root = ET.fromstring(m.group(0))
                icik = str(int(root.findtext("issuer/issuerCik") or "0"))
                owners = {str(int(o.findtext("reportingOwnerId/rptOwnerCik") or "0")) for o in root.iter("reportingOwner")}
                if icik in FILER_CIKS or fl["cik"] not in owners:
                    rec["skip"] = 1         # 버크셔 자신의 주식(임원 신고)이나 다른 사람 신고는 제외
                else:
                    buy = sell = 0.0
                    bv = sv = 0.0
                    after = None
                    afters = set()
                    for t in root.iter("nonDerivativeTransaction"):
                        code = (t.findtext("transactionCoding/transactionCode") or "").strip()
                        try:
                            sh = float(t.findtext("transactionAmounts/transactionShares/value") or 0)
                            px = float(t.findtext("transactionAmounts/transactionPricePerShare/value") or 0)
                        except ValueError:
                            continue
                        try:
                            after = float(t.findtext("postTransactionAmounts/sharesOwnedFollowingTransaction/value"))
                            afters.add(((t.findtext("ownershipNature/natureOfOwnership/value") or "").strip(), after))
                        except (TypeError, ValueError):
                            pass
                        if code == "P":
                            buy += sh; bv += sh * px
                        elif code == "S":
                            sell += sh; sv += sh * px
                    if len({k for k, _ in afters}) > 1:
                        after = None        # 자회사 여러 계좌로 나눠 보유하면 한 계좌 숫자만 나오므로 표시 안 함
                    rec.update({"n": root.findtext("issuer/issuerName") or "",
                                "tk": (root.findtext("issuer/issuerTradingSymbol") or "").strip().upper(),
                                "buy": buy, "bv": bv, "sell": sell, "sv": sv, "after": after})
            except Exception:
                rec["skip"] = 1
            seen[acc] = rec
            new += 1
    for acc in [a for a, r in seen.items() if r.get("d", "") < cutoff]:
        del seen[acc]
    out = []
    for acc, r in seen.items():
        if r.get("skip") or not (r.get("buy") or r.get("sell")):
            continue
        b = r["buy"] >= r["sell"]
        sh, val = (r["buy"], r["bv"]) if b else (r["sell"], r["sv"])
        avg = f" (평균 ${val / sh:,.2f})" if sh and val else ""
        t = f"장내 {'매수' if b else '매도'} {sh:,.0f}주{avg}" + (f" → 보유 {r['after']:,.0f}주" if r.get("after") else "")
        out.append({"d": r["d"], "src": "F4", "form": "Form 4", "act": "buy" if b else "sell", "by": r["by"],
                    "c": "", "tk": r.get("tk", ""), "n": r.get("n", ""), "pct": None, "sh": r.get("after"),
                    "t": t, "u": r["u"]})
    log(f"Form 4: 새로 읽음 {new}건, 매매 {len(out)}건")
    return out


# ---------------------------------------------------------------- 뉴스
NEWS_QUERIES = [
    ("en", '"Berkshire Hathaway" stake shares'),
    ("en", '"Berkshire Hathaway" buys shares'),
    ("en", '"Berkshire Hathaway" sells shares'),
    ("en", 'Berkshire raises stake'),
    ("en", 'Berkshire cuts stake'),
    ("en", 'Buffett new stake'),
    ("en", 'Druckenmiller stake'),
    ("en", 'Druckenmiller buys shares'),
    ("en", 'Druckenmiller sells shares'),
    ("en", '"Duquesne Family Office" stake'),
    ("ko", "버크셔 지분 매수"),
    ("ko", "버크셔 지분 매도"),
    ("ko", "버핏 지분"),
    ("ko", "드러켄밀러 지분"),
]
BUY_RE = re.compile(r"\b(buys?|bought|acquires?|acquired|purchases?|purchased|boosts?|raises?|raised|increases?|increased|"
                    r"lifts?|grows?|adds?|added|ups|takes? (?:a )?(?:new )?(?:position|stake)|new (?:position|stake)|"
                    r"initiates?)\b|매수|사들|매입|지분 확대|지분 늘|비중 확대|신규 편입|순매수|취득", re.I)
SELL_RE = re.compile(r"\b(sells?|sold|trims?|trimmed|cuts?|reduces?|reduced|lowers?|lowered|decreases?|decreased|"
                     r"dumps?|exits?|exited|unloads?|offloads?|divests?|slashes?|pares?)\b|매도|처분|팔|지분 축소|지분 줄|"
                     r"비중 축소|순매도|전량", re.I)
# 증권사로서의 '목표주가·투자의견'(보유 변화가 아님)은 제외
ANALYST_RE = re.compile(r"target|upgrade|downgrade|\brating\b|overweight|underweight|equal[- ]weight|reiterat|coverage|"
                        r"outlook|forecast|to buy|buy list|stocks? to|\bpicks?\b|\bnames\b|\bsays?\b|\bsees?\b|recommend|"
                        r"director|\bceo\b|executive|insider|employee|임원|bullish|bearish|\bbest\b|\btop\b|strategist|analyst|economist|\bcall\b|\?|"
                        r"목표가|목표주가|투자의견|상향|하향|리포트|보고서|전망|추천|애널리스트|분석", re.I)
# 실제 지분·주식 보유를 뜻하는 낱말이 있어야 매매 기사로 인정
OWN_RE = re.compile(r"stake|shares of|\bshares\b|position|holding|\binterest in|지분|보유|주식 \d|만주|대량보유", re.I)
NAME_RE = re.compile(r"(?:stake|shares|position|holdings?|interest) (?:in|of) (.+?)(?:\s*\(|\s+to\s|\s+above|\s+below|\s+after|"
                     r"\s+following|\s+as\s|\s+by\s|\s+-\s|,|$)", re.I)
NAME2_RE = re.compile(r"(?:raises|lifts|boosts|increases|cuts|reduces|trims|lowers|sells|buys|acquires|ups)\s+(?:its\s+)?"
                      r"(.+?)\s+(?:voting\s+)?(?:stake|holding|shares|position)", re.I)
TICKER2_RE = re.compile(r"\(([A-Z]{2,5})\)")
SUFFIX_RE = re.compile(r"\b(inc|incorporated|corp|corporation|co|company|plc|se|sa|ag|nv|ltd|limited|group|holdings?|"
                       r"the|class [a-c]|cl [a-c]|com|new|del|adr|ads|n\.v|s\.a)\b\.?", re.I)


def norm_name(s):
    s = SUFFIX_RE.sub(" ", s.lower().replace("&", " and "))
    return re.sub(r"[^a-z0-9]+", " ", s).strip()
TICKER_RE = re.compile(r"\((?:NASDAQ|NYSE|NYSEARCA|NYSEAMERICAN|AMEX|BATS|CBOE|OTC\w*|TSX|LON)\s*:\s*([A-Z][A-Z0-9.\-]{0,6})\)")
MS_RE = re.compile(r"Berkshire|Buffett|Duquesne|Druckenmiller|버크셔|버핏|드러켄밀러|듀케인", re.I)
# 매매가 아닌 인물 기사(어록·사망·조언·'만약' 등)는 제외
NOISE_RE = re.compile(r"death|died|dies|passed away|funeral|warn|letter|lesson|advice|quote|wisdom|secret|\brules?\b|"
                      r"would|wouldn't|could|should|if you|how to|^(?:why|what|how)\b|\bhe\b|like buffett|copy|retire|"
                      r"annual meeting|tracker|foundation|\bgates\b|사망|별세|어록|조언|비결|교훈", re.I)
B_RE = re.compile(r"Berkshire|Buffett|버크셔|버핏", re.I)


def build_news(cache):
    store = cache.setdefault("news", {})
    got = 0
    for lang, q in NEWS_QUERIES:
        params = "hl=en-US&gl=US&ceid=US:en" if lang == "en" else "hl=ko&gl=KR&ceid=KR:ko"
        url = f"https://news.google.com/rss/search?q={quote_plus(q + ' when:60d')}&{params}"
        try:
            r = WEB.get(url, timeout=30)
            root = ET.fromstring(r.content)
        except Exception as e:
            log(f"뉴스 오류({q}): {e.__class__.__name__}")
            continue
        for it in root.iter("item"):
            title = htmllib.unescape((it.findtext("title") or "").strip())
            link = (it.findtext("link") or "").strip()
            src = (it.findtext("source") or "").strip()
            try:
                d = parsedate_to_datetime(it.findtext("pubDate")).astimezone(timezone.utc).strftime("%Y-%m-%d")
            except Exception:
                d = NOW.strftime("%Y-%m-%d")
            if src and title.endswith(" - " + src):
                title = title[: -len(src) - 3]
            k = re.sub(r"\W+", "", title.lower())[:120]
            if not k or k in store:
                continue
            # 제목에서 버크셔·버핏·듀케인·드러켄밀러가 '주어'인 매매 기사만 남김
            if not MS_RE.search(title) or ANALYST_RE.search(title) or not OWN_RE.search(title) or NOISE_RE.search(title):
                continue
            mm = MS_RE.search(title)
            ms_pos = mm.start()
            b = BUY_RE.search(title, ms_pos)
            s = SELL_RE.search(title, ms_pos)
            if not b and not s:
                continue
            if b and s:
                act = "buy" if b.start() < s.start() else "sell"
            else:
                act = "buy" if b else "sell"
            tm = TICKER_RE.search(title) or TICKER2_RE.search(title)
            nm = NAME_RE.search(title) or NAME2_RE.search(title)
            store[k] = {"d": d, "src": "news", "act": act, "t": title, "u": link, "p": src, "lang": lang,
                        "tk": tm.group(1) if tm else "", "n": nm.group(1).strip() if nm else "",
                        "by": "B" if B_RE.search(mm.group(0)) else "D"}
            got += 1
        time.sleep(1)
    cutoff = (NOW - timedelta(days=WINDOW_DAYS)).strftime("%Y-%m-%d")
    for k in [k for k, v in store.items() if v["d"] < cutoff or ANALYST_RE.search(v["t"]) or not OWN_RE.search(v["t"])
              or NOISE_RE.search(v["t"]) or not MS_RE.search(v["t"])]:
        del store[k]
    for v in store.values():            # 예전에 저장된 기사도 회사명·티커를 다시 뽑음
        tm = TICKER_RE.search(v["t"]) or TICKER2_RE.search(v["t"])
        nm = NAME_RE.search(v["t"]) or NAME2_RE.search(v["t"])
        v["tk"] = tm.group(1) if tm else ""
        v["n"] = nm.group(1).strip() if nm else ""
    log(f"뉴스: 새 기사 {got}건, 최근 2달 보관 {len(store)}건")
    return sorted(store.values(), key=lambda x: x["d"], reverse=True)


# ---------------------------------------------------------------- CUSIP → 티커
def update_cusip_map(cmap, wanted):
    """1) SEC 결제실패(FTD) 자료의 CUSIP·티커 쌍  2) OpenFIGI 무료 조회(실행마다 일부씩) 로 채웁니다."""
    meta = cmap.setdefault("_meta", {})
    month = NOW.strftime("%Y-%m")
    if meta.get("ftd") != month:
        added = 0
        for back in range(0, 6):
            d = (NOW.replace(day=1) - timedelta(days=back * 28))
            for half in ("a", "b"):
                url = f"https://www.sec.gov/files/data/fails-deliver-data/cnsfails{d.strftime('%Y%m')}{half}.zip"
                r = sec_get(url, tries=2)
                if r is None:
                    continue
                try:
                    z = zipfile.ZipFile(io.BytesIO(r.content))
                    for name in z.namelist():
                        for line in z.read(name).decode("latin-1").splitlines()[1:]:
                            p = line.split("|")
                            if len(p) >= 3 and len(p[1]) == 9 and p[2] and p[1] not in cmap:
                                cmap[p[1]] = p[2].strip()
                                added += 1
                except Exception:
                    continue
        meta["ftd"] = month
        log(f"티커: SEC FTD 자료에서 {added}개 추가")
    todo = [c for c in wanted if c and c not in cmap and len(c) == 9]
    budget = int(os.environ.get("FIGI_BATCHES", "90"))
    done = 0
    for i in range(0, len(todo), 10):
        if done >= budget:
            break
        jobs = [{"idType": "ID_CUSIP", "idValue": c} for c in todo[i:i + 10]]
        try:
            r = WEB.post("https://api.openfigi.com/v3/mapping", json=jobs, timeout=30)
            if r.status_code == 429:
                time.sleep(30)
                continue
            res = r.json()
        except Exception:
            break
        for job, out in zip(jobs, res):
            best = ""
            for d in (out.get("data") or []):
                if d.get("exchCode") == "US" and d.get("ticker"):
                    best = d["ticker"]
                    break
                if not best and d.get("ticker"):
                    best = d["ticker"]
            cmap[job["idValue"]] = best.replace("/", ".")
        done += 1
        time.sleep(2.6)       # 키 없이 분당 25회 제한
    if done:
        log(f"티커: OpenFIGI {done * 10}개 조회 (남은 미확인 {max(0, len(todo) - done * 10)}개)")


# ---------------------------------------------------------------- 섹터 · 시가총액
SECTOR_FILE = os.path.join(ROOT, "sector_map.json")
SECTORS = ["정보기술", "헬스케어", "금융", "경기소비재", "커뮤니케이션", "산업재", "필수소비재", "에너지",
           "소재", "유틸리티", "부동산", "ETF·펀드", "기타"]
FUND_RE = re.compile(r"\bETF\b|\bTR(UST)?\b|\bFD\b|\bFUND\b|SPDR|ISHARES|VANGUARD|INVESCO|PROSHARES|SELECT SECTOR|"
                     r"\bINDEX\b|DIREXION|WISDOMTREE|GLOBAL X|ARK |SCHWAB|\bJPMORGAN .*ETF|MUNI|INCOME FD", re.I)


TICKER_SECTOR = {"GOOGL": "커뮤니케이션", "GOOG": "커뮤니케이션", "META": "커뮤니케이션", "V": "금융", "MA": "금융",
                 "PYPL": "금융", "AXP": "금융", "FI": "금융", "FIS": "금융", "GPN": "금융", "AMZN": "경기소비재"}


ADR_RE = re.compile(r"\bADR|\bADS\b|SPONSORED|DEPOSIT|\bAMERN?\s+DEP", re.I)


def sic_to_sector(sic):
    """SEC 업종코드(SIC) → 11개 산업 분류(GICS와 비슷하게)."""
    try:
        s = int(sic)
    except (TypeError, ValueError):
        return ""
    if s in (6798,) or 6500 <= s <= 6599:
        return "부동산"
    if s in (6221, 6722, 6726):
        return "ETF·펀드"
    if s == 6324:
        return "헬스케어"         # 건강보험(유나이티드헬스 등)
    if s == 3559:
        return "정보기술"         # 반도체 장비(ASML·램리서치 등)
    if 3020 <= s <= 3021 or 3100 <= s <= 3199:
        return "경기소비재"       # 신발·가죽·가방
    if 6000 <= s <= 6799 or s in (9995,):
        return "금융"
    if s in (1311, 1381, 1382, 1389, 5171, 5172, 4610, 4612, 4613, 4619) or 2900 <= s <= 2999 or s in (4922, 4923):
        return "에너지"
    if 1000 <= s <= 1499 or 2400 <= s <= 2499 or 2600 <= s <= 2699 or 3000 <= s <= 3399 \
            or (2800 <= s <= 2899 and not 2830 <= s <= 2844):
        return "소재"
    if 2830 <= s <= 2836 or 3841 <= s <= 3851 or 8000 <= s <= 8099 or s in (5122, 5047, 8731):
        return "헬스케어"
    if 2840 <= s <= 2844 or 100 <= s <= 999 or 2000 <= s <= 2199 or 5400 <= s <= 5499 or s in (5912, 5141, 5180):
        return "필수소비재"
    if 3570 <= s <= 3579 or 3661 <= s <= 3679 or 3820 <= s <= 3829 or 7370 <= s <= 7379 or s in (3577, 3672, 3674, 5045):
        return "정보기술"
    if 4800 <= s <= 4899 or 2700 <= s <= 2799 or 7800 <= s <= 7999:
        return "커뮤니케이션"
    if 4900 <= s <= 4999:
        return "유틸리티"
    if 3020 <= s <= 3021 or 3140 <= s <= 3149 or 2200 <= s <= 2399 or 2500 <= s <= 2599 or s == 3651 or 3711 <= s <= 3716 or s == 3751 or 3900 <= s <= 3999 \
            or 5200 <= s <= 5999 or 7000 <= s <= 7299 or 8200 <= s <= 8299:
        return "경기소비재"
    if 1520 <= s <= 1531:
        return "경기소비재"       # 주택 건설사(레나 등) — 국제 업종 분류(GICS)와 같게
    if 1500 <= s <= 1799 or 3400 <= s <= 3569 or 3580 <= s <= 3699 or 3700 <= s <= 3899 or 4000 <= s <= 4799 \
            or 5000 <= s <= 5199 or 7300 <= s <= 7399 or 8700 <= s <= 8799:
        return "산업재"
    return "기타"


def sic_lookup(cik):
    """data.sec.gov 회사 정보 앞부분(수 KB)만 읽어 업종코드를 얻습니다."""
    url = f"https://data.sec.gov/submissions/CIK{int(cik):010d}.json"
    for i in range(2):
        wait = 0.12 - (time.time() - _last[0])
        if wait > 0:
            time.sleep(wait)
        _last[0] = time.time()
        try:
            with SEC.get(url, timeout=(5, 10), stream=True, headers={"Accept-Encoding": "identity"}) as r:
                if r.status_code == 404:
                    return ["", ""]
                if r.status_code != 200:
                    time.sleep(2)
                    continue
                head = b""
                for chunk in r.iter_content(2048):
                    head += chunk
                    if b'"sicDescription"' in head and len(head) > 600 or len(head) > 8192:
                        break
            m = re.search(rb'"sic"\s*:\s*"(\d*)"', head)
            d = re.search(rb'"sicDescription"\s*:\s*"([^"]*)"', head)
            return [m.group(1).decode() if m else "", d.group(1).decode("utf-8", "ignore") if d else ""]
        except Exception:
            time.sleep(1)
    return ["", ""]


def enrich(f13, cmap):
    """보유 종목마다 섹터(sx)와 시가총액(mc)을 붙이고, 섹터별 비중을 계산합니다."""
    smap = load_json(SECTOR_FILE, {})
    meta = smap.setdefault("_meta", {})
    sics = smap.setdefault("sic", {})        # cik -> [sic, 설명]
    shares_out = smap.setdefault("so", {})   # cik -> 발행주식수
    t2c = smap.setdefault("t2c", {})         # 티커 -> cik
    today = NOW.strftime("%Y-%m-%d")

    if meta.get("t2c") != today:
        r = sec_get("https://www.sec.gov/files/company_tickers.json")
        if r is not None:
            t2c.clear()
            for v in r.json().values():
                t2c[str(v["ticker"]).upper().replace(".", "-")] = str(v["cik_str"])
            meta["t2c"] = today
            log(f"섹터: 티커→회사번호 {len(t2c)}개")

    # 발행주식수(SEC XBRL frames) — 분기 기준일이 바뀌거나 1주일 지나면 다시 받음
    period = f13.get("latest", {}).get("period", "")
    if period and (meta.get("so_period") != period or meta.get("so_day", "") < (NOW - timedelta(days=7)).strftime("%Y-%m-%d")):
        y, m = int(period[:4]), int(period[5:7])
        q = (m - 1) // 3 + 1
        frames = []
        for back in range(3, -1, -1):          # 오래된 것부터 → 최신 값으로 덮어씀
            qq, yy = q - back, y
            while qq <= 0:
                qq += 4
                yy -= 1
            frames.append(f"CY{yy}Q{qq}I")
        nq, ny = (q % 4) + 1, y + (1 if q == 4 else 0)
        frames.append(f"CY{ny}Q{nq}I")
        got = 0
        for fr in frames:
            for concept in ("us-gaap/CommonStockSharesOutstanding", "dei/EntityCommonStockSharesOutstanding"):
                r = sec_get(f"https://data.sec.gov/api/xbrl/frames/{concept}/shares/{fr}.json", tries=2, timeout=60)
                if r is None:
                    continue
                try:
                    for row in r.json().get("data", []):
                        if row.get("val"):
                            shares_out[str(row["cik"])] = row["val"]
                            got += 1
                except Exception:
                    pass
        meta["so_period"], meta["so_day"] = period, today
        log(f"시총: 발행주식수 {len(shares_out)}개 회사 (읽은 값 {got})")

    items = f13["holdings"] + f13["exits"]
    order = sorted(items, key=lambda h: -max(h["v"], h["pv"]))
    need = []
    for h in order:
        cik = t2c.get((h.get("tk") or "").upper().replace(".", "-").replace("/", "-"))
        h["_cik"] = cik
        if cik and cik not in sics and cik not in need:
            need.append(cik)
    budget = int(os.environ.get("SIC_BUDGET", "1500"))
    t0 = time.time()
    done_n = 0
    for cik in need[:budget]:
        if time.time() - t0 > 90:           # 한 번에 1분 30초까지만(갱신을 빨리 끝내려고), 나머지는 다음 실행 때
            break
        done_n += 1
        sics[cik] = sic_lookup(cik)
        if done_n % 200 == 0:
            save_json(SECTOR_FILE, smap)
    if need:
        log(f"섹터: 업종코드 {done_n}개 조회 ({time.time() - t0:.0f}초, 남은 {max(0, len(need) - done_n)}개)")
    save_json(SECTOR_FILE, smap)

    # 주식 종류가 여러 개인 회사(레나 A·B 등)는 발행주식수가 종류별로만 공시돼 위 자료에 없음
    # → 희석 가중평균 주식수(EPS 계산용, 전체 합계)로 대신합니다. 1주일에 한 번만 다시 확인.
    so_cc = smap.setdefault("so_cc", {})
    week_ago = (NOW - timedelta(days=7)).strftime("%Y-%m-%d")
    t1, n_cc = time.time(), 0
    for h in order:
        cik = h.get("_cik")
        if not cik or shares_out.get(cik):
            continue
        ent = so_cc.get(cik)
        if not ent or ent[0] < week_ago:
            if time.time() - t1 > 60:
                break
            val = None
            for concept in ("WeightedAverageNumberOfDilutedSharesOutstanding", "WeightedAverageNumberOfSharesOutstandingBasic"):
                r = sec_get(f"https://data.sec.gov/api/xbrl/companyconcept/CIK{int(cik):010d}/us-gaap/{concept}.json",
                            tries=2, timeout=30)
                if r is None:
                    continue
                try:
                    arr = [u for u in r.json().get("units", {}).get("shares", []) if u.get("val")]
                    if arr:
                        last = max(u["end"] for u in arr)
                        if last >= (NOW - timedelta(days=400)).strftime("%Y-%m-%d"):
                            val = max(u["val"] for u in arr if u["end"] == last)
                except Exception:
                    pass
                if val:
                    break
            ent = so_cc[cik] = [today, val]
            n_cc += 1
        if ent[1]:
            shares_out[cik] = ent[1]
    if n_cc:
        log(f"시총: 여러 종류 주식 회사 {n_cc}곳 주식수 보충")

    sw = {k: [0.0, 0] for k in SECTORS}
    for h in items:
        cik = h.pop("_cik", None)
        sec = ""
        if FUND_RE.search(h["n"] or "") and not (cik and sics.get(cik, [""])[0] not in ("", "6221", "6722", "6726")):
            sec = "ETF·펀드"
        elif (h.get("tk") or "").upper() in TICKER_SECTOR:
            sec = TICKER_SECTOR[h["tk"].upper()]
        elif cik and cik in sics:
            sec = sic_to_sector(sics[cik][0]) or ("ETF·펀드" if not sics[cik][0] else "기타")
        else:
            sec = "기타"
        h["sx"] = SECTORS.index(sec)
        so = shares_out.get(cik) if cik else None
        px = (h["v"] / h["s"]) if h["s"] else ((h["pv"] / h["ps"]) if h["ps"] else 0)
        mc = round(px * so / 1e6) if (so and px) else None          # 백만 달러 (SEC 발행주식수 × 13F 주가)
        if ADR_RE.search(h.get("cl") or "") or ADR_RE.search(h["n"] or ""):
            h["adr"] = 1
            mc = None        # 해외 주식 예탁증서(ADR)는 1주당 원주 비율을 몰라 시총을 정확히 못 구함
        elif mc and mc > 6e6:
            mc = None        # 6조 달러 초과는 계산 오류로 보고 버림
        h["mc"] = mc
        if h["st"] != "exit":
            sw[sec][0] += h["w"]
            sw[sec][1] += 1
    secs = [{"i": SECTORS.index(k), "n": k, "w": round(v[0], 3), "c": v[1]} for k, v in sw.items() if v[1]]
    secs.sort(key=lambda x: -x["w"])
    log("섹터 비중: " + ", ".join(f"{x['n']} {x['w']:.1f}%" for x in secs[:6]))
    return secs


# ---------------------------------------------------------------- 착시 보정
def trade_value(h):
    """주가 변화 효과를 뺀 실제 매매액 = 늘거나 줄어든 주식 수 × 주가(이번 분기, 없으면 직전 분기)."""
    px = (h["v"] / h["s"]) if h["s"] else ((h["pv"] / h["ps"]) if h["ps"] else 0)
    return round((h["s"] - h["ps"]) * px)


def merge_cusip_changes(f13):
    """회사 재편·이름 변경으로 증권번호(CUSIP)만 바뀐 종목은 '신규 매수 + 전량 매도'로 잘못 잡힙니다.
    티커가 같은 '신규'와 '전량 매도'를 한 종목으로 합칩니다."""
    exits_by_tk = {}
    for e in f13["exits"]:
        if e.get("tk"):
            exits_by_tk.setdefault(e["tk"].upper(), []).append(e)
    merged = set()
    for h in f13["holdings"]:
        if h["st"] != "new" or not h.get("tk"):
            continue
        cands = exits_by_tk.get(h["tk"].upper())
        if not cands:
            continue
        e = cands.pop(0)
        h["ps"], h["pv"], h["pw"] = e["ps"], e["pv"], e["pw"]
        h["oc"] = e["c"]                    # 예전 증권번호
        hb = h.setdefault("by", {})
        for k, v in (e.get("by") or {}).items():
            if k in hb:
                hb[k]["ps"], hb[k]["pw"] = v["ps"], v["pw"]
                hb[k]["st"] = _st(hb[k]["s"], hb[k]["ps"])
            else:
                hb[k] = v
        h["st"] = "add" if h["s"] > h["ps"] * 1.0005 else "cut" if h["s"] < h["ps"] * 0.9995 else "hold"
        merged.add(id(e))
    if merged:
        f13["exits"] = [e for e in f13["exits"] if id(e) not in merged]
        log(f"착시 보정: 증권번호만 바뀐 종목 {len(merged)}개를 한 종목으로 합침")


# ---------------------------------------------------------------- 합산
def aggregate(f13, g_events, news, cmap):
    """최근 2달 자료를 종목별로 합칩니다."""
    agg = {}

    def slot(key, name, ticker):
        a = agg.get(key)
        if a is None:
            a = agg[key] = {"k": key, "tk": ticker, "n": name, "buy": 0, "sell": 0, "f13": None, "g": [], "news": []}
        if ticker and not a["tk"]:
            a["tk"] = ticker
        if name and not a["n"]:
            a["n"] = name
        return a

    tk2cusip = {}
    for h in f13["holdings"] + f13["exits"]:
        tk = cmap.get(h["c"], "")
        if tk:
            tk2cusip.setdefault(tk, h["c"])
        if h["st"] == "hold":
            continue
        a = slot(h["c"], h["n"], tk)
        a["f13"] = {"st": h["st"], "ds": h["s"] - h["ps"], "dv": h["v"] - h["pv"], "tv": h.get("tv", 0),
                    "w": h["w"], "pw": h["pw"], "by": h.get("by", {})}
        if h["st"] in ("new", "add"):
            a["buy"] += 1
        else:
            a["sell"] += 1
    for e in g_events:
        key = e["c"] or tk2cusip.get(e.get("tk", "")) or ("T:" + e["tk"] if e.get("tk") else e["n"])
        a = slot(key, e["n"], cmap.get(e["c"], "") or e.get("tk", ""))
        a["g"].append(e)
        if e["act"] == "buy":
            a["buy"] += 1
        elif e["act"] == "sell":
            a["sell"] += 1
    name_idx = {}
    for h in f13["holdings"] + f13["exits"]:
        nn = norm_name(h["n"])
        if len(nn) >= 4:
            name_idx.setdefault(nn, h)
    for n in news:
        if not n.get("tk") and n.get("n"):
            nn = norm_name(n["n"])
            h = name_idx.get(nn)
            if h is None and len(nn) >= 5:
                h = next((v for k, v in name_idx.items() if k.startswith(nn + " ") or nn.startswith(k + " ")), None)
            if h is not None and cmap.get(h["c"]):
                n["tk"] = cmap[h["c"]]
        if not n.get("tk"):
            continue
        key = tk2cusip.get(n["tk"], "T:" + n["tk"])
        a = slot(key, "", n["tk"])
        a["news"].append(n)
        a["buy" if n["act"] == "buy" else "sell"] += 1
    out = []
    only13 = sorted([a for a in agg.values() if not a["g"] and not a["news"]],
                    key=lambda a: -abs(a["f13"]["tv"] if a["f13"] else 0))
    drop = {id(a) for a in only13[1500:]}       # 13F만 있는 종목은 금액 변화 큰 1500개까지만
    for a in agg.values():
        if id(a) in drop:
            continue
        a["net"] = "buy" if a["buy"] > a["sell"] else "sell" if a["sell"] > a["buy"] else "mix"
        a["last"] = max([e["d"] for e in a["g"]] + [n["d"] for n in a["news"]] + [""])
        out.append(a)
    return out


def main():
    started = time.time()
    cache = load_json(CACHE_FILE, {})
    cmap = load_json(CUSIP_FILE, {})
    status = {"lastChecked": NOW.strftime("%Y-%m-%d %H:%M UTC"), "ok": True, "errors": []}
    old = load_json(DATA_FILE, {})
    if (old.get("schema") or 0) < 3:         # 추적 기관이 바뀌면 예전 기관의 기록은 버림
        for k in ("g", "news", "guru_hist", "f4"):
            cache.pop(k, None)
        old = {}
        log("추적 기관 변경: 예전 13G·뉴스·대가 기록 초기화")

    try:
        f13, changed13 = build_13f(cache)
    except Exception as e:
        traceback.print_exc()
        status["errors"].append(f"13F: {e}")
        f13 = old.get("f13") or {"holdings": [], "exits": [], "latest": {}, "prev": {}}
    try:
        g_events = build_13g(cache)
    except Exception as e:
        traceback.print_exc()
        status["errors"].append(f"13G: {e}")
        g_events = old.get("g13", [])
    try:
        news = build_news(cache)
    except Exception as e:
        traceback.print_exc()
        status["errors"].append(f"뉴스: {e}")
        news = old.get("news", [])

    # 화면에 먼저 보일 종목부터 티커 확인
    changes = [h for h in f13["holdings"] if h["st"] != "hold"] + f13["exits"]
    changes.sort(key=lambda h: -abs(h["s"] - h["ps"]) * ((h["v"] / h["s"]) if h["s"] else 0))
    wanted = [e["c"] for e in g_events] + [h["c"] for h in changes[:2000]] + [h["c"] for h in f13["holdings"][:3000]]
    try:
        update_cusip_map(cmap, list(dict.fromkeys(wanted)))
    except Exception as e:
        status["errors"].append(f"티커: {e}")
    save_json(CUSIP_FILE, cmap)

    for h in f13["holdings"] + f13["exits"]:
        h["tk"] = cmap.get(h["c"], "")
    for e in g_events:
        e["tk"] = cmap.get(e["c"], "") or e.get("tk", "")
    merge_cusip_changes(f13)
    for h in f13["holdings"] + f13["exits"]:
        h["tv"] = trade_value(h)
    import signal

    def _alarm(*_):
        raise TimeoutError("시간 초과")
    signal.signal(signal.SIGALRM, _alarm)
    signal.alarm(540)                       # 섹터·시총 단계는 최대 9분
    try:
        sectors = enrich(f13, cmap)
        signal.alarm(0)
    except Exception as e:
        traceback.print_exc()
        signal.alarm(0)
        status["errors"].append(f"섹터: {e}")
        sectors = old.get("sectors", [])
        for h in f13["holdings"] + f13["exits"]:
            h.setdefault("sx", 12)
            h.setdefault("mc", None)

    # Form 4의 '보유 주식수'가 13F 보유의 절반도 안 되면 자회사 한 계좌 숫자이므로 표시하지 않음
    by_tk = {h.get("tk"): h for h in f13["holdings"] if h.get("tk")}
    for e in g_events:
        h = by_tk.get(e.get("tk"))
        if e.get("src") == "F4" and e.get("sh") and h and h["s"] and e["sh"] < h["s"] * 0.5:
            e["sh"] = None
            e["t"] = e["t"].split(" → 보유")[0]

    # 직전 신고가 없어 '보고'로만 남은 13G 정정은 직전 13F 주식수와 비교해 매수/매도 판단
    by_c = {h["c"]: h for h in f13["holdings"] + f13["exits"]}
    for e in g_events:
        h = by_c.get(e.get("c"))
        if e["act"] != "info" or not h or not e.get("sh") or not h.get("ps"):
            continue
        k = e.get("by")
        base = (h.get("by") or {}).get(k, {}).get("ps") or h["ps"]
        if e["sh"] < base * 0.995:
            e["act"], e["t"] = "sell", f"지분 축소 (직전 13F {base:,.0f}주 → {e['sh']:,.0f}주)"
        elif e["sh"] > base * 1.005:
            e["act"], e["t"] = "buy", f"지분 확대 (직전 13F {base:,.0f}주 → {e['sh']:,.0f}주)"

    # 13F 이후 새로 5% 이상 신고된 종목은 보유 목록에 추가(매수 반영)
    held = {h["c"] for h in f13["holdings"]}
    extra = []
    since = f13.get("latest", {}).get("period", "")
    for e in g_events:
        if e["act"] == "buy" and e["c"] and e["c"] not in held and e["d"] > since:
            extra.append({"c": e["c"], "tk": e.get("tk", ""), "n": e["n"], "pct": e["pct"], "d": e["d"], "u": e["u"]})
            held.add(e["c"])

    gurus_data = old.get("gurus")
    try:
        import gurus
        gurus.U = sys.modules[__name__]
        signal.alarm(600)                   # 대가 분석 단계는 최대 10분
        g = gurus.build(f13, SECTORS, cache)
        signal.alarm(0)
        if g:
            gurus_data = g
    except Exception as e:
        signal.alarm(0)
        traceback.print_exc()
        status["errors"].append(f"대가 분석: {e}")

    ai_data = old.get("ai")
    try:
        import ai_pick
        ai_pick.U = sys.modules[__name__]
        signal.alarm(480)                   # AI 단계는 최대 8분
        ai_data = ai_pick.run(gurus_data, force="--ai" in sys.argv)
        signal.alarm(0)
    except Exception as e:
        signal.alarm(0)
        traceback.print_exc()
        status["errors"].append(f"AI 실적 전망: {e}")

    data = {
        "schema": SCHEMA,
        "updated": NOW.strftime("%Y-%m-%d %H:%M UTC"),
        "windowDays": WINDOW_DAYS,
        "windowFrom": (NOW - timedelta(days=WINDOW_DAYS)).strftime("%Y-%m-%d"),
        "f13": f13,
        "g13": g_events,
        "news": news,
        "extra": extra,
        "sectors": sectors,
        "gurus": gurus_data,
        "ai": ai_data,
        "sectorNames": SECTORS,
        "agg": aggregate(f13, g_events, news, cmap),
    }
    save_json(DATA_FILE, data)
    save_json(CACHE_FILE, cache)
    status["ok"] = not status["errors"]
    status["seconds"] = round(time.time() - started)
    status["counts"] = {"holdings": len(f13["holdings"]), "exits": len(f13["exits"]), "g13": len(g_events),
                        "news": len(news), "tickers": len(cmap) - 1}
    status["log"] = LOG[-40:]
    save_json(STATUS_FILE, status, compact=False)
    log(f"완료 ({status['seconds']}초)")


if __name__ == "__main__":
    main()
