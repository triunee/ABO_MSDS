"""가짜 모델 — GPU 없이 큐 · 저장 · 화면 · 장애 처리를 시험한다. 추론하지 않는다.

정해진 시간만큼 기다린 뒤 다음 중 하나를 돌려준다.
- 텍스트가 val 문서(data/text/)와 똑같으면 그 문서의 저장된 모델 출력(outputs/{qlora_r1|base_fs}/val/)
- 그 밖에는 제품명이 "가짜 모델 출력"이고 나머지는 비어 있는 JSON

  MSDS_BACKEND=fake MSDS_DATA_DIR=data/db/fake python3 -m app.worker   # API도 같은 MSDS_DATA_DIR로 켠다
  MSDS_FAKE_SECONDS=3       건당 기다리는 시간(초)
  MSDS_FAKE_MODE=ok         ok · error(추론 오류) · invalid(JSON이 아닌 출력)

- 시간과 토큰 수는 None으로 남긴다. 가짜 시간이 성능 수치로 쓰이지 않게.
- 실제 결과와 섞이지 않게, 저장 폴더가 기본값(data/db)이거나 PostgreSQL의 DB 이름이 fake로 끝나지 않으면 워커가 시작하지 않는다.
"""
from __future__ import annotations

import csv
import json
import os
import time
from pathlib import Path
from urllib.parse import urlsplit

from app.backends import MODELS
from app.settings import DEFAULT_DATA_DIR, ROOT, data_dir, database_url

MODES = ("ok", "error", "invalid")
SAVED = {"qlora": "qlora_r1", "base": "base_fs"}  # model_name → 저장된 val 출력 폴더
_EMPTY = {"value": None, "source_status": "자료없음"}
PLACEHOLDER = {
    "product_name": {"value": "가짜 모델 출력", "source_status": "기재"},
    "recommended_use": _EMPTY,
    "use_restrictions": _EMPTY,
    "supplier": {"company_name": None, "address": None, "emergency_phone": None},
    "ingredients": [],
    "ghs_classification": [],
    "signal_word": _EMPTY,
    "hazard_statements": [],
    "list_status": {"ingredients": "자료없음", "ghs_classification": "자료없음", "hazard_statements": "자료없음"},
}


class FakeBackend:
    name = "fake"

    def __init__(self, seconds: float = 3.0, mode: str = "ok"):
        if mode not in MODES:
            raise RuntimeError(f"MSDS_FAKE_MODE는 {' · '.join(MODES)} 중 하나여야 합니다: {mode}")
        if not 0 <= seconds < float("inf"):
            raise RuntimeError(f"MSDS_FAKE_SECONDS는 0 이상의 초여야 합니다: {seconds}")
        self.seconds, self.mode = seconds, mode

    @classmethod
    def from_env(cls) -> "FakeBackend":
        if data_dir() == DEFAULT_DATA_DIR.resolve():
            raise RuntimeError("가짜 모델 결과가 실제 DB에 섞이지 않게 MSDS_DATA_DIR을 따로 지정하세요(예: data/db/fake).")
        url = database_url()
        if url and not urlsplit(url).path.endswith("fake"):
            raise RuntimeError("가짜 모델 결과가 실제 DB에 섞이지 않게 PostgreSQL의 DB 이름을 fake로 끝내세요(예: msds_fake).")
        value = os.getenv("MSDS_FAKE_SECONDS") or "3"
        try:
            seconds = float(value)
        except ValueError:
            raise RuntimeError(f"MSDS_FAKE_SECONDS는 0 이상의 초여야 합니다: {value}") from None
        return cls(seconds, os.getenv("MSDS_FAKE_MODE") or "ok")

    def load(self) -> None:
        """올릴 모델이 없다."""

    def predict(self, text: str, model_name: str) -> dict:
        if model_name not in MODELS:
            raise ValueError(f"model은 {MODELS} 중 하나: {model_name}")
        time.sleep(self.seconds)
        if self.mode == "error":
            raise RuntimeError("가짜 추론 오류(MSDS_FAKE_MODE=error)")
        raw = ("JSON이 아닌 가짜 출력" if self.mode == "invalid"
               else _saved_output(text, model_name) or json.dumps(PLACEHOLDER, ensure_ascii=False))
        return {"raw": raw, "model_name": model_name, "seconds": None, "input_tokens": None, "output_tokens": None,
                "hit_max_new_tokens": None, "prompt_version": None, "base": "fake", "adapter": None, "fewshot_doc_ids": []}


def _saved_output(text: str, model_name: str, root: Path = ROOT) -> str | None:
    """텍스트가 같은 val 문서의 저장된 출력. data/splits.csv의 val만 본다."""
    with open(root / "data" / "splits.csv", encoding="utf-8-sig", newline="") as f:
        val_ids = [row["doc_id"] for row in csv.DictReader(f) if row["split"] == "val"]
    for doc_id in val_ids:
        source = root / "data" / "text" / f"{doc_id}.txt"
        output = root / "outputs" / SAVED[model_name] / "val" / f"{doc_id}.json"
        if source.is_file() and output.is_file() and source.read_text(encoding="utf-8") == text:
            return output.read_text(encoding="utf-8")
    return None
