"""서버 실행 설정(환경 변수). RAG 설정은 app/rag/settings.py."""
from __future__ import annotations

import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_DATA_DIR = ROOT / "data" / "db"


def data_dir() -> Path:
    """DB · 업로드 PDF · meta를 두는 폴더. MSDS_DATA_DIR로 바꾼다(상대 경로는 저장소 루트 기준)."""
    value = os.getenv("MSDS_DATA_DIR")
    return (ROOT / Path(value).expanduser()).resolve() if value else DEFAULT_DATA_DIR


def redis_url() -> str:
    return os.getenv("MSDS_REDIS_URL") or "redis://127.0.0.1:6379/0"


def _seconds(name: str, default: int) -> int:
    value = os.getenv(name) or str(default)
    if not value.isdigit() or int(value) < 1:
        raise RuntimeError(f"{name}는 1 이상의 정수(초)여야 합니다: {value}")
    return int(value)


def job_timeout() -> int:
    """작업 1건의 제한 시간(초). 실제 모델로 재서 다시 정한다."""
    return _seconds("MSDS_JOB_TIMEOUT", 300)


def lease_seconds() -> int:
    """처리 중인 작업이 이 시간(초) 동안 갱신되지 않으면 워커가 죽은 것으로 본다."""
    return _seconds("MSDS_LEASE_SECONDS", 60)
