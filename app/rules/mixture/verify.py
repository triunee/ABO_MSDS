"""3항 성분으로 계산한 혼합물 분류와 2항에 적힌 분류를 비교한다(개인 확장, report/decisions_personal.md 2026-12-19).

- 문서가 맞다 · 틀리다를 정하지 않는다. 혼합물 시험 자료로 분류한 문서는 계산과 달라도 맞을 수 있다.
- review_status를 바꾸지 않는다. 결과는 rule_json의 mixture_check 자리에만 들어간다.
- 함유량은 범위이고 성분 자료도 서로 다르므로 두 번 계산한다.
  최소: 하한 함유량 + 모든 자료가 인정하는 분류, 분류를 모르는 성분은 뺌
  최대: 상한 함유량 + 한 자료라도 인정하는 분류, 분류를 모르는 성분은 가장 심한 구분으로 봄
- 모르는 성분을 무해하다고 보지 않는다. 예외는 NOT_CLASSIFIED뿐이다.
"""
from __future__ import annotations

import re
import unicodedata
from decimal import Decimal
from typing import Any, Optional

from core.normalize import canon_hazard_class, norm_cas, norm_category, parse_content, squash

from ..tables.loader import load_substance_ghs, substance_table_sha256
from . import rules
from .rules import Part

RULE_VERSION = "v1"
HAZARDS = {  # 항목 → (정규 분류명, 계산 함수, 고시 별표 1의 위치)
    "skin": ("피부 부식성/피부 자극성", rules.skin, "고시 별표 1 3.2 라"),
    "eye": ("심한 눈 손상성/눈 자극성", rules.eye, "고시 별표 1 3.3 라"),
    "sens": ("피부 과민성", rules.skin_sensitisation, "고시 별표 1 3.4 다"),
}
# 자료에는 "자료없음"이지만 분류되지 않는다고 보는 물질. 고시는 급성 독성 계산에서만 물을 예로 든다 —
# 이 세 항목까지 넓힌 것은 우리 결정이다(report/decisions_personal.md 2026-12-19). 물 말고는 넣지 않는다.
NOT_CLASSIFIED = {"7732-18-5": "물"}

MATCH, BORDERLINE, INSUFFICIENT = "MATCH", "BORDERLINE", "INSUFFICIENT"
DOC_WEAKER, DOC_STRONGER = "DOC_WEAKER", "DOC_STRONGER"
MISMATCH = {DOC_WEAKER, DOC_STRONGER}

_OPEN = Decimal("1e-9")  # "10% 미만"의 상한. 10과 같다고 보면 10% 이상 기준에 걸린다
_LAST_LT = re.compile(r"<\d+(?:\.\d+)?[^\d]*$")
_AFTER_LAST_NUM = re.compile(r"\d([^\d]*)$")


# ---------------------------------------------------------------- 입력 읽기
def content_bounds(content: Optional[str]) -> tuple[Decimal, Decimal, bool]:
    """함유량 → (하한, 상한, 읽었는지). 못 읽으면 0~100%로 본다."""
    parsed = parse_content(content)
    if parsed is None:
        return Decimal(0), Decimal(100), False
    lo, hi = (min(Decimal(str(v)), Decimal(100)) for v in parsed)
    s = squash(unicodedata.normalize("NFKC", str(content)).replace("%", ""))
    tail = _AFTER_LAST_NUM.search(s)
    if _LAST_LT.search(s) or (tail and "미만" in tail.group(1)):
        hi -= _OPEN
    return lo, hi, True


def hazard_keys(name: Optional[str]) -> set[str]:
    """분류명 → HAZARDS 키. 별칭표에 없으면 낱말로 찾는다(모르는 표기를 "분류 없음"으로 읽지 않으려고).
    피부 · 호흡기 과민성을 나누지 않은 이름은 "sens?"."""
    canon, _ = canon_hazard_class(name)
    for key, (title, _, _) in HAZARDS.items():
        if canon == title:
            return {key}
    s = (squash(canon) or "").lower()
    has = lambda *words: any(w in s for w in words)  # noqa: E731
    if has("과민", "감작", "sensiti"):
        if not has("피부", "skin"):
            return set()
        return {"sens?"} if has("호흡기", "respirat") else {"sens"}
    out = set()
    if has("피부", "skin") and has("부식", "자극", "corros", "irrit"):
        out.add("skin")
    if has("눈", "eye") and has("손상", "자극", "damage", "irrit"):
        out.add("eye")
    return out


def is_nameless(name: Optional[str]) -> bool:
    """분류명 자리에 이름이 없음(비었거나 "구분2"만 있는 출력). 어떤 항목인지 알 수 없다.
    이런 줄이 있으면 "2항에 없음 = 계산과 일치"라고 하지 않는다."""
    return len(re.sub(r"구분|category|cat|[^가-힣a-z]", "", (squash(name) or "").lower())) < 2


def category_number(category: Optional[str]) -> Optional[int]:
    m = re.search(r"\d", norm_category(category) or "")
    return int(m.group()) if m else None


def _substance(cas: Optional[str]) -> Optional[dict[str, dict[str, list[str]]]]:
    """CAS → {자료: {항목: [구분 표기]}}. 분류를 모르면 None. 빈 dict 자료는 "그 항목은 분류되지 않음"."""
    if cas in NOT_CLASSIFIED:
        return {"rule": {}}
    entry = load_substance_ghs().get(cas) if cas else None
    if not entry:
        return None
    out: dict[str, dict[str, list[str]]] = {}
    for source, info in entry.items():
        found = out.setdefault(source, {})
        for hazard, category in info["classes"]:
            for key in hazard_keys(hazard):
                found.setdefault(key, []).append(category)
    return out


def _part(amount: Decimal, sources: Optional[dict], upper: bool) -> Part:
    """성분 하나의 최소(upper=False) · 최대(upper=True) 모습."""
    if sources is None:  # 모르는 성분 — 최대 판정에서만 쓴다
        return Part(amount, 1, 1, Decimal("0.1"))

    def level(key: str) -> Optional[int]:
        per = [[category_number(c) for c in s.get(key, [])] for s in sources.values()]
        if upper:
            return min((n for ns in per for n in ns), default=None)
        return max(n for ns in per for n in ns) if all(per) else None

    per = [[norm_category(c) or "" for c in s.get("sens", [])] for s in sources.values()]
    cats, limit = [c for cs in per for c in cs], None
    if upper and cats:  # 1A인지 알 수 없으면 1A일 수 있다고 본다
        limit = Decimal("1") if all(c.endswith("B") for c in cats) else Decimal("0.1")
    elif not upper and all(per):
        limit = Decimal("0.1") if all(c.endswith("A") for c in cats) else Decimal("1")
    return Part(amount, level("skin"), level("eye"), limit)


# ---------------------------------------------------------------- 비교
def _severity(n: Optional[int]) -> int:
    return 0 if n is None else 10 - n


def compare(doc: Optional[int], low: Optional[int], high_known: Optional[int], high: Optional[int]) -> str:
    """문서 구분 · 최소 판정 · 최대 판정(아는 성분만) · 최대 판정(모르는 성분 포함) → 다섯 가지 결과."""
    if _severity(doc) < _severity(low):
        return DOC_WEAKER
    if _severity(doc) > _severity(high):
        return DOC_STRONGER
    if low == high:
        return MATCH
    if low != high_known and _severity(doc) <= _severity(high_known):
        return BORDERLINE
    return INSUFFICIENT


def _label(n: Optional[int]) -> Optional[str]:
    return None if n is None else f"구분 {n}"


def _message(result: str, doc: Optional[int], low: Optional[int], high: Optional[int], n_unknown: int) -> str:
    written = f"추출한 2항에는 {_label(doc)}로 되어 있습니다" if doc else "추출한 2항에는 이 분류가 없습니다"
    if result == DOC_WEAKER:
        calc = _label(low) if low == high else f"{_label(low)} ~ {_label(high)}"
        return f"성분으로 계산하면 {calc} 분류가 예상되지만 {written}. 추출이 잘못됐는지, 혼합물 시험 자료로 분류한 문서인지 확인하세요."
    if result == DOC_STRONGER:
        return f"{written}. 적힌 성분만으로는 근거를 찾지 못했습니다."
    if result == MATCH:
        return "성분으로 계산한 결과와 같습니다."
    if result == BORDERLINE:
        return "함유량 범위나 성분 자료의 차이에 따라 결과가 달라집니다."
    return f"근거 부족: 분류를 모르는 성분 {n_unknown}개."


def _contributors(key: str, rows: list[dict]) -> list[dict]:
    """그 항목의 분류가 있는 성분과 자료별 구분. 눈 항목에는 피부 부식성 구분 1도 들어간다."""
    out = []
    for r in rows:
        if r["sources"] is None:
            continue
        cats = {}
        for source, found in r["sources"].items():
            texts = [norm_category(c) for c in found.get(key, [])]
            if key == "eye" and any(category_number(c) == 1 for c in found.get("skin", [])):
                texts.append("피부 구분 1")
            cats[source] = " · ".join(dict.fromkeys(t for t in texts if t)) or None
        if any(cats.values()):
            out.append({"name": r["name"], "cas": r["cas"], "content": r["content"], "category": cats})
    return out


def verify(label: dict[str, Any]) -> dict[str, Any]:
    """보정 뒤 추출 JSON → mixture_check. 성분 · 분류 목록만 읽으므로 다른 칸이 스키마를 어겨도 된다."""
    out: dict[str, Any] = {"rule_version": RULE_VERSION, "substance_table": f"sha256:{substance_table_sha256()}",
                           "applicable": True, "reason": None, "items": [], "unknown_ingredients": [], "source_dates": {}}
    ingredients = label["ingredients"]
    if len(ingredients) < 2:
        return {**out, "applicable": False, "reason": "성분이 1개라 혼합물 계산을 하지 않음" if ingredients else "성분 정보가 없음"}

    rows = []
    for i in ingredients:
        cas = norm_cas(i["cas_number"])
        lo, hi, read = content_bounds(i["content"])
        rows.append({"name": i["chemical_name"], "cas": cas, "content": i["content"], "lo": lo, "hi": hi,
                     "content_read": read, "sources": _substance(cas)})
        for source, info in load_substance_ghs().get(cas, {}).items():
            out["source_dates"][source] = max(out["source_dates"].get(source, ""), info["fetched_at"])
    known = [r for r in rows if r["sources"] is not None]
    unknown = [r for r in rows if r["sources"] is None]
    out["unknown_ingredients"] = [{"name": r["name"], "cas": r["cas"], "content": r["content"],
                                   "reason": "성분표에 분류 없음" if r["cas"] else "CAS 없음"} for r in unknown]
    out["unread_contents"] = [r["name"] for r in rows if not r["content_read"]]

    written: dict[str, list[Optional[int]]] = {}
    for g in label["ghs_classification"]:
        for key in hazard_keys(g["hazard_class"]):
            written.setdefault(key, []).append(category_number(g["category"]))

    nameless = any(is_nameless(g["hazard_class"]) for g in label["ghs_classification"])

    low_parts = [_part(r["lo"], r["sources"], False) for r in known]
    high_known = [_part(r["hi"], r["sources"], True) for r in known]
    high_parts = high_known + [_part(r["hi"], None, True) for r in unknown]
    for key, (title, rule, basis) in HAZARDS.items():
        low, hk, high = rule(low_parts, False), rule(high_known, True), rule(high_parts, True)
        numbers = written.get(key, [])
        doc = min((n for n in numbers if n is not None), default=None)
        if (numbers and doc is None) or (not numbers and ((nameless and low is None) or (key == "sens" and "sens?" in written))):
            result, message = INSUFFICIENT, "2항의 분류명이나 구분을 읽지 못해 비교하지 않았습니다."
        else:
            result = compare(doc, low, hk, high)
            message = _message(result, doc, low, high, len(unknown))
            if nameless and not numbers:  # 빠진 분류가 그 줄일 수 있다 — 숨기지 않고 알린다
                message += " 분류명 없이 추출된 줄이 있습니다."
        out["items"].append({"hazard": title, "document": _label(doc), "calc_min": _label(low), "calc_max": _label(high),
                             "result": result, "message": message, "basis": basis, "ingredients": _contributors(key, rows)})
    return out


def mixture_check(label: Any) -> dict[str, Any]:
    """서빙 · 화면용. 참고 정보라서 여기서 실패해도 추출 결과 저장을 막지 않는다. 사유는 남긴다."""
    try:
        return verify(label)
    except Exception as e:  # noqa: BLE001
        return {"rule_version": RULE_VERSION, "applicable": False, "reason": f"계산 실패: {type(e).__name__}", "items": []}
