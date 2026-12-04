# -*- coding: utf-8 -*-
"""
AI 실적 전망 TOP 10
  투자 대가 5인이 뽑은 종목(규칙 점수) + SEC 선행 신호를 Claude에게 넘기고,
  Claude가 웹 검색으로 회사 가이던스·애널리스트 예상치·최근 실적 발표를 확인해
  '향후 1년 실적이 가장 좋을 것으로 보이는 10개'를 고릅니다.

  · 깃허브 비밀값 ANTHROPIC_API_KEY 가 있어야 동작 (없으면 건너뜀)
  · 비용을 아끼려고 하루 1번(한국 날짜 기준)만 실행, 후보가 크게 바뀌면 다시 실행
  · 모델: 비밀값/변수 AI_MODEL (기본 claude-sonnet-5-5)
"""
import json
import os
import re
import time
from datetime import timedelta

import update as U

AI_FILE = os.path.join(U.ROOT, "ai_pick.json")
API = "https://api.anthropic.com/v1/messages"
MODEL_DEFAULT = "claude-sonnet-5-5"
SEARCH_TOOLS = ["web_search_20260318", "web_search_20250305"]
GNAME = {"b": "버핏", "d": "드러켄밀러", "l": "린치", "g": "그레이엄", "gr": "그린블랫"}


def kst_today():
    return (U.NOW + timedelta(hours=9)).strftime("%Y-%m-%d")


USE = ("b", "d")      # 사용자가 정한 투자자: 워런 버핏, 스탠리 드러켄밀러


def candidates(g):
    """버핏 TOP10 + 드러켄밀러 TOP10을 합친 후보(중복 제거)와, 각 종목을 고른 투자자 목록."""
    pool, who = {}, {}
    for k in USE:
        for x in g.get("by", {}).get(k, []):
            pool.setdefault(x["tk"], x)
            who.setdefault(x["tk"], []).append(GNAME[k])
    return pool, who


def inv_score(x):
    """투자자 분석 점수 = (버핏 점수 + 드러켄밀러 점수) ÷ 2. 한 사람이 평가하지 않은(원칙에 안 맞는) 종목은 그 사람 몫 0점."""
    S = x.get("S") or {}
    if not any(k in S for k in USE):
        return None
    return round(sum(S.get(k, 0) for k in USE) / len(USE), 1)


def pct(v):
    return "-" if v is None else f"{v * 100:+.0f}%"


def table(pool, who):
    lines = ["티커 | 회사 | 섹터 | 시총($B) | 고른 투자자 | 투자자 분석 점수(버핏·드러켄밀러 평균) | 버핏 점수 | 드러켄밀러 점수 | PER | ROE | 최근분기 매출·순이익 전년비 | 수주잔고·선수금 전년비 | 재고·매출채권 전년비 | 영업이익률 | 현금/이익 | 1년 주가"]
    for tk, x in pool.items():
        S, m, ld = x.get("S", {}), x.get("m", {}), x.get("ld", {})
        sc = " | ".join(str(round(S[k])) if k in S else "평가 안 함" for k in USE)
        lines.append(" | ".join([
            tk, (x.get("n") or "")[:28], x.get("sec", ""), f"{(x.get('mc') or 0) / 1e3:.0f}", ",".join(who.get(tk, [])),
            str(inv_score(x) if inv_score(x) is not None else "-"), sc,
            str(m.get("pe") or "-"), pct(m.get("roe")),
            f"{ld.get('q', '')} {pct(ld.get('q_rev'))}·{pct(ld.get('q_ni'))}",
            f"{pct(ld.get('rpo'))}·{pct(ld.get('dr'))}", f"{pct(ld.get('inv'))}·{pct(ld.get('ar'))}",
            pct(ld.get("om")), str(ld.get("cfo_ni") or "-"), pct(m.get("mom")),
        ]))
    return "\n".join(lines)


PROMPT = """당신은 미국 주식 애널리스트입니다. 아래 후보는 워런 버핏과 스탠리 드러켄밀러의 투자 원칙을 숫자 규칙으로 바꿔 각자 고른 TOP10을 합친 종목들이고, 표에는 두 사람의 점수와 SEC 공시에서 뽑은 실적 선행 신호가 있습니다.

할 일: 이 후보 중에서 **위험이 낮고, 투자자 분석 점수가 높으며, 향후 12개월 이익(EPS)이 늘어날 것으로 예상되는 10개**를 고르세요.
- 웹 검색으로 각 유력 후보의 최근 실적 발표, 회사 가이던스, 애널리스트 컨센서스(향후 12개월·다음 회계연도 EPS·매출 예상), 큰 위험 요인을 확인하세요. 검색은 꼭 필요한 곳에 쓰세요(최대 {max_uses}회).
- 판단 기준: ① 컨센서스·가이던스상 향후 이익 성장률 ② 예상치가 최근 상향되는지 ③ 표의 SEC 선행 신호(수주잔고·선수금 증가, 최근 분기 성장 가속, 재고·매출채권이 매출보다 덜 늘어남, 이익률 개선, 현금이 이익만큼 들어옴) ④ 버핏·드러켄밀러 점수(두 사람 모두 높을수록 가산).
- 일회성 이익(자산 매각·평가이익 등)으로 부풀려진 성장은 낮게 보세요.
- 고른 10개마다 **위험도(risk_score, 0~100, 낮을수록 안전)**를 매기세요. ① 지금 드러난 위험(가이던스 하향, 이익률 하락, 소송·규제, 경영진 문제, 수주 감소, 과도한 부채 등) ② 앞으로 위험이 생길 가능성(고객 쏠림, 경기·가격에 크게 흔들리는 사업, 일시적 호황, 높은 주가 배수, 실행 지연 가능성)을 함께 봅니다. 35 미만=낮음, 35~60=보통, 60 초과=높음.
- 사용자가 정한 중요도: **① 위험도(가장 중요) → ② 투자자 분석 점수(표의 '투자자 분석 점수'와 고른 투자자 수) → ③ 향후 1년 실적 전망**. 10개를 고를 때도 이 순서를 따르세요. 실적 전망이 좋아도 위험이 높으면 빼고, 위험이 비슷하면 투자자 분석 점수가 높은 종목을 고르세요. 단, 향후 1년 실적이 줄어들 것으로 보이는 종목은 고르지 마세요.
- 순위(rank)는 위험도가 낮은 순서로 매기고, 위험도가 같으면 투자자 분석 점수가 높은 순으로 매기세요.
- 반드시 표에 있는 티커만 고르세요. 확인되지 않은 숫자를 지어내지 마세요. 찾지 못했으면 null로 두세요.
- 고른 10개마다 **예상 주가 상승률**을 적으세요: 최근 1달 안에 나온 애널리스트 평균(컨센서스) 목표주가와 그 기준 주가로 계산한 상승률(예: "+25% (평균 목표가 $319, 11/24 기준)"). 평균을 못 찾으면 개별 목표가 범위를 쓰고, 그것도 없거나 자료끼리 크게 엇갈리면 null. 오래된(1달 넘은) 목표가는 쓰지 마세요.
- 근거 URL은 검색 결과에 실제로 나온 주소를 글자 그대로 복사하세요. 주소를 추측하거나 고쳐 만들지 마세요.
- 지금 이익이 크더라도 일시적 요인(전쟁·공급 차질 등으로 생긴 고점)이면 향후 1년 성장은 낮게 보세요.

오늘(한국 날짜): {today}

후보 표:
{table}

답은 아래 형식의 JSON 하나만, <json>과 </json> 사이에 쓰세요. 설명 문장은 한국어로 짧게.
<json>
{{"top": [{{"tk": "티커", "rank": 1, "score": 0-100(실적 전망), "risk_score": 0-100(낮을수록 안전), "eps_growth": "예: +18% (FY2027 컨센서스)" 또는 null, "rev_growth": "예: +9%" 또는 null, "price_upside": "예: +25% (평균 목표가 $319, 11/24 기준)" 또는 null, "upside_pct": 25 또는 null, "why": "왜 1년 실적이 좋을지 1~2문장", "risk": "지금 위험과 앞으로 생길 수 있는 위험 1~2문장", "sources": ["근거 URL", "..."]}}],
 "method": "이번 선정에서 무엇을 중시했는지 1~2문장"}}
</json>"""


def call_claude(key, model, prompt, max_uses):
    headers = {"x-api-key": key, "anthropic-version": "2023-06-01", "content-type": "application/json"}
    last_err = ""
    for tool in SEARCH_TOOLS:
        messages = [{"role": "user", "content": prompt}]
        body = {"model": model, "max_tokens": 8000, "messages": messages,
                "tools": [{"type": tool, "name": "web_search", "max_uses": max_uses}]}
        searches, blocks = 0, []
        for _ in range(6):                       # pause_turn 이면 이어서 요청
            try:
                r = U.WEB.post(API, headers=headers, json=body, timeout=300)
            except Exception as e:
                last_err = f"연결 오류 {e.__class__.__name__}"
                break
            if r.status_code == 400 and "tool" in r.text.lower() and tool != SEARCH_TOOLS[-1]:
                last_err = "검색 도구 버전 미지원"
                break                            # 다음(옛) 도구 버전으로
            if r.status_code != 200:
                return None, f"API 오류 {r.status_code}: {r.text[:200]}", 0
            js = r.json()
            content = js.get("content", [])
            blocks.extend(content)
            searches += sum(1 for b in content if b.get("type") == "server_tool_use")
            if js.get("stop_reason") == "pause_turn":
                messages = messages + [{"role": "assistant", "content": content}]
                body["messages"] = messages
                continue
            text = "".join(b.get("text", "") for b in blocks if b.get("type") == "text")
            return text, None, searches
        else:
            return None, "응답이 끝나지 않음", searches
    return None, last_err or "알 수 없는 오류", 0


def parse(text, pool):
    m = re.search(r"<json>(.*?)</json>", text or "", re.S)
    raw = m.group(1) if m else (text or "")
    a, b = raw.find("{"), raw.rfind("}")
    js = json.loads(raw[a:b + 1])
    out, seen = [], set()
    for x in js.get("top", []):
        tk = str(x.get("tk", "")).upper().strip()
        if tk not in pool or tk in seen:
            continue                              # 후보에 없는 티커는 버림(지어낸 종목 방지)
        seen.add(tk)
        src = [u for u in (x.get("sources") or []) if isinstance(u, str) and u.startswith("http")][:4]
        try:
            score = max(0, min(100, float(x.get("score"))))
        except (TypeError, ValueError):
            score = None
        try:
            risk = max(0, min(100, float(x.get("risk_score"))))
        except (TypeError, ValueError):
            risk = None
        try:
            upn = float(x.get("upside_pct")) if x.get("upside_pct") is not None else None
        except (TypeError, ValueError):
            upn = None
        out.append({"tk": tk, "score": score, "rs": risk, "inv": inv_score(pool[tk]), "eps": x.get("eps_growth"), "rev": x.get("rev_growth"),
                    "up": (str(x.get("price_upside"))[:120] if x.get("price_upside") else None), "upn": upn,
                    "why": str(x.get("why") or "")[:300], "risk": str(x.get("risk") or "")[:200], "src": src})
    # ① 위험도 낮은 순 → ② 투자자 분석 점수 높은 순 → ③ 실적 전망 점수 높은 순. 위험도가 없으면 맨 뒤
    out.sort(key=lambda z: (z["rs"] is None, z["rs"] if z["rs"] is not None else 100,
                            -(z["inv"] if z["inv"] is not None else -1), -(z["score"] or 0)))
    return out[:10], str(js.get("method") or "")[:300]


def run(g, force=False):
    """g = 투자 대가 결과. 결과(dict) 또는 이전 결과를 돌려줌."""
    prev = U.load_json(AI_FILE, {})
    key = os.environ.get("ANTHROPIC_API_KEY", "").strip()
    if not g:
        return prev or None
    pool, who = candidates(g)
    if not key:
        return prev or {"status": "nokey"}
    same_day = prev.get("day") == kst_today()
    overlap = len(set(prev.get("pool", [])) & set(pool)) / max(1, len(pool))
    if same_day and overlap >= 0.7 and prev.get("top") and not force:
        return prev                              # 오늘 이미 했고 후보도 거의 같음 → 비용 아끼기
    model = os.environ.get("AI_MODEL", "").strip() or MODEL_DEFAULT
    max_uses = int(os.environ.get("AI_MAX_SEARCH", "20"))
    prompt = PROMPT.format(max_uses=max_uses, today=kst_today(), table=table(pool, who))
    t0 = time.time()
    text, err, searches = call_claude(key, model, prompt, max_uses)
    if err:
        U.log(f"AI 실적 전망 실패: {err}")
        res = dict(prev) if prev.get("top") else {}
        res.update({"status": "error", "error": err, "tried": U.NOW.strftime("%Y-%m-%d %H:%M UTC")})
        U.save_json(AI_FILE, res, compact=False)
        return res
    try:
        top, method = parse(text, pool)
    except Exception as e:
        U.log(f"AI 답을 읽지 못함: {e}")
        res = dict(prev) if prev.get("top") else {}
        res.update({"status": "error", "error": "AI 답 형식 오류", "tried": U.NOW.strftime("%Y-%m-%d %H:%M UTC")})
        U.save_json(AI_FILE, res, compact=False)
        return res
    for z in top:
        x = pool[z["tk"]]
        z.update({"n": x.get("n"), "sec": x.get("sec"), "mc": x.get("mc"), "who": who.get(z["tk"], []),
                  "S": x.get("S", {}), "ld": x.get("ld", {}), "px": x.get("px", {})})
    res = {"status": "ok", "day": kst_today(), "asOf": U.NOW.strftime("%Y-%m-%d %H:%M UTC"), "model": model,
           "searches": searches, "seconds": round(time.time() - t0), "pool": sorted(pool), "top": top, "method": method}
    U.save_json(AI_FILE, res, compact=False)
    U.log(f"AI 실적 전망: {model}, 검색 {searches}회, {len(top)}개 선정 ({res['seconds']}초)")
    return res


# ---------------------------------------------------------------- 예약된 Claude(구독)가 쓰는 명령
#   python ai_pick.py prompt        → 오늘 후보 표가 들어간 지시문 출력
#   python ai_pick.py save 답.txt    → Claude 답(<json>…</json>)을 검사해 ai_pick.json 저장
def _load_gurus():
    d = U.load_json(U.DATA_FILE, {})
    return d.get("gurus") or {}


def save_external(text, model="Claude (구독)", searches=None):
    g = _load_gurus()
    pool, who = candidates(g)
    top, method = parse(text, pool)
    if len(top) < 5:
        raise SystemExit(f"후보 안의 유효한 종목이 {len(top)}개뿐이라 저장하지 않음")
    for z in top:
        x = pool[z["tk"]]
        z.update({"n": x.get("n"), "sec": x.get("sec"), "mc": x.get("mc"), "who": who.get(z["tk"], []),
                  "S": x.get("S", {}), "ld": x.get("ld", {}), "px": x.get("px", {})})
    res = {"status": "ok", "day": kst_today(), "asOf": U.NOW.strftime("%Y-%m-%d %H:%M UTC"), "model": model,
           "searches": searches, "pool": sorted(pool), "top": top, "method": method, "via": "subscription"}
    U.save_json(AI_FILE, res, compact=False)
    print(f"저장 완료: {len(top)}개 → {', '.join(z['tk'] for z in top)}")


if __name__ == "__main__":
    import sys
    if len(sys.argv) >= 2 and sys.argv[1] == "prompt":
        g = _load_gurus()
        pool, who = candidates(g)
        print(PROMPT.format(max_uses=20, today=kst_today(), table=table(pool, who)))
    elif len(sys.argv) >= 3 and sys.argv[1] == "save":
        n = int(sys.argv[3]) if len(sys.argv) >= 4 else None
        save_external(open(sys.argv[2], encoding="utf-8").read(), searches=n)
    else:
        print("사용법: python ai_pick.py prompt | python ai_pick.py save 답.txt [검색횟수]")
