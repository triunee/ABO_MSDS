"""서버 실행 설정(환경 변수). RAG 설정은 app/rag/settings.py."""
from __future__ import annotations

import os
from pathlib import Path
from typing import Optional
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_DATA_DIR = ROOT / "data" / "db"
DEFAULT_QLORA_LABEL = "QLoRA r1"


def data_dir() -> Path:
    """DB · 업로드 PDF · meta를 두는 폴더. MSDS_DATA_DIR로 바꾼다(상대 경로는 저장소 루트 기준)."""
    value = os.getenv("MSDS_DATA_DIR")
    return (ROOT / Path(value).expanduser()).resolve() if value else DEFAULT_DATA_DIR


def database_url() -> Optional[str]:
    """PostgreSQL 주소(postgresql://사용자@주소:포트/DB이름). 비어 있으면 저장 폴더의 SQLite를 쓴다.
    비밀번호는 주소에 적지 않고 PGPASSWORD로 준다 — 주소는 로그에 남을 수 있다."""
    value = os.getenv("MSDS_DATABASE_URL")
    if not value:
        return None
    parts = urlsplit(value)
    if parts.scheme != "postgresql" or not parts.path.strip("/"):
        raise RuntimeError("MSDS_DATABASE_URL은 postgresql://사용자@주소:포트/DB이름 모양이어야 합니다.")
    if parts.password or "password=" in parts.query:
        raise RuntimeError("MSDS_DATABASE_URL에 비밀번호를 적지 말고 PGPASSWORD로 주세요.")
    return value


def qlora_label() -> str:
    """화면 · MCP에 보일 qlora 모델 이름. DB의 model_name("qlora")은 그대로 두고 표시만 바꾼다.
    transformers 백엔드는 eval/experiment.json의 r1 어댑터를 쓰므로 기본값이 맞다.
    vLLM에 다른 어댑터를 올리면 API에 MSDS_QLORA_LABEL로 준다(예: "QLoRA r4_bf16_full")."""
    return (os.getenv("MSDS_QLORA_LABEL") or "").strip() or DEFAULT_QLORA_LABEL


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
