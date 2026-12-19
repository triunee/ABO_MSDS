"""추론 백엔드 — 1~3항 텍스트를 받아 모델 출력 문자열을 돌려주는 부분을 갈아 끼우는 자리.

MSDS_BACKEND로 고른다.
  transformers  기본값. app/model.py(베이스 4bit + r1 어댑터)
  vllm          OpenAI 호환 vLLM 서버(app/backends/vllm_backend.py). Continuous Batching · Guided Decoding 지원
  fake          GPU 없이 큐 · 저장 · 화면을 시험할 때. 결과와 시간은 모델 성능이 아니다(app/backends/fake.py)

백엔드를 추가하려면 아래 Backend 모양을 지키고 get_backend()에 이름을 넣는다.
프롬프트는 어느 백엔드든 core/prompt.build_messages로 만든다(학습 · 평가 · 서빙 공유).
"""
from __future__ import annotations

import os
from functools import lru_cache
from typing import Protocol

MODELS = ("qlora", "base")
DEFAULT_BACKEND = "transformers"


class Backend(Protocol):
    name: str  # meta에 남긴다 — 어느 백엔드가 만든 결과인지

    def load(self) -> None:
        """모델을 올린다. 여러 번 불러도 된다. 올리지 못하면 RuntimeError."""

    def predict(self, text: str, model_name: str) -> dict:
        """1~3항 텍스트 → app/model.predict_detail과 같은 키의 dict.
        raw(모델 출력 원문) · seconds · input_tokens · output_tokens · hit_max_new_tokens ·
        prompt_version · base · adapter · fewshot_doc_ids. 재지 않은 값은 None.
        추론하지 못하면 RuntimeError."""


@lru_cache(maxsize=1)
def get_backend() -> Backend:
    """MSDS_BACKEND의 백엔드(프로세스에 하나). 설정이 잘못됐으면 RuntimeError."""
    name = os.getenv("MSDS_BACKEND") or DEFAULT_BACKEND
    if name == "transformers":
        from app.backends.transformers_backend import TransformersBackend

        return TransformersBackend()
    if name == "vllm":
        from app.backends.vllm_backend import VllmBackend

        return VllmBackend.from_env()
    if name == "fake":
        from app.backends.fake import FakeBackend

        return FakeBackend.from_env()
    raise RuntimeError(f"MSDS_BACKEND는 transformers · vllm · fake 중 하나여야 합니다: {name}")
