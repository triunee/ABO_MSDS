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
