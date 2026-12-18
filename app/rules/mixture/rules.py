"""고용노동부고시 제2026-26호 [별표 1]의 혼합물 분류 기준 — 성분 자료로 분류하는 부분만.

원문: https://www.law.go.kr/LSW/admRulBylInfoPLinkR.do?bylSeq=3214887&admRulSeq=2100000278320&viewerPopYn=Y
함수는 구분 번호(1이 가장 심함) 또는 None(분류되지 않음)을 돌려준다.
1A · 1B · 1C와 2A · 2B는 구분 번호로만 본다.
"""
from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from typing import Optional


@dataclass(frozen=True)
class Part:
    """성분 하나. amount는 함유량(%), skin · eye는 그 성분의 구분 번호,
    sens_limit은 피부 과민성 성분일 때 혼합물을 과민성으로 분류하는 함유량(1A는 0.1, 그 밖은 1.0)."""
    amount: Decimal
    skin: Optional[int] = None
    eye: Optional[int] = None
    sens_limit: Optional[Decimal] = None


def _grade(one: list[Decimal], two: list[Decimal], limit: int, non_additive: bool) -> Optional[int]:
    """피부(3.2) · 눈(3.3)의 공통 모양. one · two는 구분 1 · 구분 2 성분의 함유량.

    가산 방식: 구분 1 합 ≥ limit → 1. 10 × 구분 1 합 + 구분 2 합 ≥ 10 → 2
    (고시의 "구분 1 합 1% 이상" · "구분 2 합 10% 이상"도 이 식에 들어 있다).
    non_additive: 가산 방식을 쓸 수 없는 성분(강산 · 강염기 · 계면활성제 등)일 때의 기준까지 본다.
    성분 하나가 구분 1이면서 1% 이상 → 1, 구분 2이면서 3% 이상 → 2.
    """
    if sum(one) >= limit or (non_additive and any(a >= 1 for a in one)):
        return 1
    if 10 * sum(one) + sum(two) >= 10 or (non_additive and any(a >= 3 for a in two)):
        return 2
    return None


def skin(parts: list[Part], non_additive: bool) -> Optional[int]:
    """3.2 피부 부식성/피부 자극성 라.3)"""
    return _grade([p.amount for p in parts if p.skin == 1], [p.amount for p in parts if p.skin == 2], 5, non_additive)


def eye(parts: list[Part], non_additive: bool) -> Optional[int]:
    """3.3 심한 눈 손상성/눈 자극성 라.3). 피부 부식성 구분 1도 구분 1로 세고, 둘 다 해당하는 성분은 한 번만 센다(주1)."""
    severe = [p for p in parts if p.skin == 1 or p.eye == 1]
    return _grade([p.amount for p in severe], [p.amount for p in parts if p.eye == 2 and p not in severe], 3, non_additive)


def skin_sensitisation(parts: list[Part], non_additive: bool = False) -> Optional[int]:
    """3.4 호흡기 또는 피부 과민성 다. 합산하지 않고 성분마다 본다."""
    return 1 if any(p.sens_limit is not None and p.amount >= p.sens_limit for p in parts) else None
