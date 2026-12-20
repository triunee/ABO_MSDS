"""vLLM 추론 백엔드 — OpenAI 호환 HTTP API(vllm serve)로 추론을 위임한다.

워커는 GPU · torch 없이 가벼운 프로세스로 여러 개 띄우고, GPU의 vLLM 서버 1대가
Continuous Batching으로 동시 요청을 묶어 처리한다.

환경 변수:
  MSDS_BACKEND=vllm
  MSDS_VLLM_URL=http://127.0.0.1:8001/v1    (필수)
  MSDS_VLLM_QLORA_MODEL=qlora               (기본: qlora — LoRA 모듈명 또는 병합 모델명)
  MSDS_VLLM_BASE_MODEL=Qwen/Qwen3-4B        (기본: Qwen/Qwen3-4B)
  MSDS_VLLM_GUIDED=0                        (1이면 src/schema.py JSON Schema로 Guided Decoding 강제)
  MSDS_VLLM_TIMEOUT=180                     (요청 제한 시간 초, 기본 180)
  MSDS_VLLM_API_KEY=                        (선택, Bearer 토큰 — 로그에 남기지 않음)
"""
from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.request
from functools import lru_cache
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from app.backends import MODELS
from core.prompt import CHAT_TEMPLATE_KWARGS, DEFAULT_PROMPT, build_messages
from eval import infer
from src.schema import MSDSLabel

ROOT = Path(__file__).resolve().parent.parent.parent
DEFAULT_QLORA_MODEL = "qlora"
DEFAULT_BASE_MODEL = "Qwen/Qwen3-4B"
DEFAULT_TIMEOUT = 180.0
_TRUTHY = {"1", "true", "yes", "on"}
_FALSY = {"0", "false", "no", "off", ""}


def _parse_bool(name: str, value: str | None, default: bool = False) -> bool:
    if value is None:
        return default
    low = value.strip().lower()
    if low in _TRUTHY:
        return True
    if low in _FALSY:
        return False
    raise RuntimeError(f"{name}는 0 또는 1이어야 합니다: {value}")


def _parse_url(value: str | None) -> str:
    if not value or not value.strip():
        raise RuntimeError("MSDS_BACKEND=vllm을 쓰려면 MSDS_VLLM_URL(예: http://127.0.0.1:8001/v1)이 필요합니다.")
    url = value.strip().rstrip("/")
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.netloc:
        raise RuntimeError(f"MSDS_VLLM_URL은 http(s)://주소 모양이어야 합니다: {value}")
    if parts.username or parts.password:
        raise RuntimeError("MSDS_VLLM_URL에 비밀번호를 적지 말고 MSDS_VLLM_API_KEY로 주세요.")
    return url


def _parse_timeout(value: str | None) -> float:
    if not value or not value.strip():
        return DEFAULT_TIMEOUT
    try:
        sec = float(value)
    except ValueError:
        raise RuntimeError(f"MSDS_VLLM_TIMEOUT은 0보다 큰 초여야 합니다: {value}") from None
    if not (0 < sec < float("inf")):
        raise RuntimeError(f"MSDS_VLLM_TIMEOUT은 0보다 큰 초여야 합니다: {value}")
    return sec


@lru_cache(maxsize=1)
def _msds_json_schema() -> dict[str, Any]:
    return MSDSLabel.model_json_schema()


def _load_prompt_spec() -> dict[str, Any]:
    """eval/experiment.json의 prompt_version · max_new_tokens와 few-shot 예시를 읽는다."""
    try:
        exp = infer.load_experiment()
    except SystemExit as issue:
        raise RuntimeError(str(issue)) from issue
    splits = infer.read_splits(infer.SPLITS_CSV)
    fewshot_ids, fewshot = infer.load_fewshot(splits, infer.TEXT_DIR, infer.LABEL_DIR)
    return {
        "prompt_version": exp.get("prompt_version") or DEFAULT_PROMPT,
        "max_new_tokens": int(exp["max_new_tokens"]),
        "adapter": exp.get("adapter"),
        "fewshot_ids": fewshot_ids,
        "fewshot": fewshot,
    }


class VllmBackend:
    name = "vllm"

    def __init__(
        self,
        base_url: str,
        qlora_model: str = DEFAULT_QLORA_MODEL,
        base_model: str = DEFAULT_BASE_MODEL,
        guided: bool = False,
        timeout: float = DEFAULT_TIMEOUT,
        api_key: str | None = None,
    ):
        self.base_url = _parse_url(base_url)
        self.qlora_model = qlora_model.strip() or DEFAULT_QLORA_MODEL
        self.base_model = base_model.strip() or DEFAULT_BASE_MODEL
        self.guided = bool(guided)
        self.timeout = timeout
        self._api_key = api_key or None
        self._spec: dict[str, Any] | None = None

    @classmethod
    def from_env(cls) -> "VllmBackend":
        return cls(
            base_url=os.getenv("MSDS_VLLM_URL") or "",
            qlora_model=os.getenv("MSDS_VLLM_QLORA_MODEL") or DEFAULT_QLORA_MODEL,
            base_model=os.getenv("MSDS_VLLM_BASE_MODEL") or DEFAULT_BASE_MODEL,
            guided=_parse_bool("MSDS_VLLM_GUIDED", os.getenv("MSDS_VLLM_GUIDED"), False),
            timeout=_parse_timeout(os.getenv("MSDS_VLLM_TIMEOUT")),
            api_key=os.getenv("MSDS_VLLM_API_KEY"),
        )

    def _headers(self) -> dict[str, str]:
        headers = {"Content-Type": "application/json", "Accept": "application/json"}
        if self._api_key:
            headers["Authorization"] = f"Bearer {self._api_key}"
        return headers

    def _request(self, method: str, path: str, body: dict | None = None) -> dict[str, Any]:
        url = f"{self.base_url}{path}"
        data = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
        req = urllib.request.Request(url, data=data, headers=self._headers(), method=method)
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                raw = resp.read().decode("utf-8")
        except urllib.error.HTTPError as issue:
            detail = issue.read().decode("utf-8", errors="replace")[:300]
            raise RuntimeError(f"vLLM HTTP {issue.code} ({path}): {detail}") from issue
        except (urllib.error.URLError, TimeoutError, OSError) as issue:
            raise RuntimeError(f"vLLM 서버에 연결하지 못했습니다({self.base_url}{path}): {issue}") from issue
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError as issue:
            raise RuntimeError(f"vLLM 응답이 JSON이 아닙니다({path}): {issue}") from issue
        if not isinstance(parsed, dict):
            raise RuntimeError(f"vLLM 응답 형식이 잘못되었습니다({path})")
        return parsed

    def _ensure_spec(self) -> dict[str, Any]:
        if self._spec is None:
            self._spec = _load_prompt_spec()
        return self._spec

    def load(self) -> None:
        """vLLM 서버의 /models를 확인해 준비 여부를 점검한다."""
        self._ensure_spec()
        resp = self._request("GET", "/models")
        served = {item.get("id") for item in (resp.get("data") or []) if isinstance(item, dict) and item.get("id")}
        if not served:
            raise RuntimeError(f"vLLM 서버({self.base_url})에 서빙 중인 모델이 없습니다.")
        if self.qlora_model not in served and self.base_model not in served:
            raise RuntimeError(
                f"vLLM 서버에 기대한 모델({self.qlora_model} 또는 {self.base_model})이 없습니다: {sorted(served)}"
            )

    def build_payload(self, text: str, model_name: str) -> tuple[dict[str, Any], dict[str, Any]]:
        """추론 요청 JSON과 메타 정보. 테스트와 실행이 같은 조립 경로를 쓴다."""
        if model_name not in MODELS:
            raise ValueError(f"model은 {MODELS} 중 하나: {model_name}")
        spec = self._ensure_spec()
        fewshot = spec["fewshot"] if model_name == "base" else ()
        messages = build_messages(text, fewshot, prompt=spec["prompt_version"])
        target_model = self.qlora_model if model_name == "qlora" else self.base_model
        payload: dict[str, Any] = {
            "model": target_model,
            "messages": messages,
            "temperature": 0.0,
            "max_tokens": spec["max_new_tokens"],
            "chat_template_kwargs": dict(CHAT_TEMPLATE_KWARGS),
        }
        if self.guided:
            payload["response_format"] = {
                "type": "json_schema",
                "json_schema": {"name": "MSDSLabel", "schema": _msds_json_schema()},
            }
        return payload, spec

    def predict(self, text: str, model_name: str) -> dict[str, Any]:
        payload, spec = self.build_payload(text, model_name)
        t0 = time.perf_counter()
        resp = self._request("POST", "/chat/completions", payload)
        elapsed = time.perf_counter() - t0
        choices = resp.get("choices") or []
        if not choices or not isinstance(choices[0], dict):
            raise RuntimeError("vLLM 응답에 choices가 비어 있습니다.")
        choice = choices[0]
        content = (choice.get("message") or {}).get("content")
        if content is None:
            raise RuntimeError("vLLM 응답에 message.content가 없습니다.")
        usage = resp.get("usage") or {}
        in_tok = usage.get("prompt_tokens")
        out_tok = usage.get("completion_tokens")
        hit_limit = choice.get("finish_reason") == "length" or (
            isinstance(out_tok, int) and out_tok >= spec["max_new_tokens"]
        )
        return {
            "raw": content,
            "model_name": model_name,
            "seconds": round(elapsed, 3),
            "input_tokens": in_tok,
            "output_tokens": out_tok,
            "hit_max_new_tokens": bool(hit_limit),
            "prompt_version": spec["prompt_version"],
            "base": f"vllm:{payload['model']}{'+guided' if self.guided else ''}",
            "adapter": spec["adapter"] if model_name == "qlora" else None,
            "fewshot_doc_ids": spec["fewshot_ids"] if model_name == "base" else [],
        }
