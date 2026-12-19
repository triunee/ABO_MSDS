"""
[김건하] PDF 추출 결과 SQLite 적재. 테이블 스키마는 동결 — 열·테이블 추가/변경 금지
(작업지시서 "PDF → SQLite 적재 → JSON 출력" 3절 참고). 개인 확장으로 추가한 작업 표는 app/jobs.py에 따로 있다.

SQLite에만 있는 문법은 이 파일 밖에서 쓰지 않는다. 여러 문장을 함께 저장할 때는 `with conn:`이 아니라 transaction(conn)을 쓴다.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator, Optional

Connection = sqlite3.Connection
Error = sqlite3.Error  # 잠금 대기 초과 등 DB가 낸 오류

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS msds_documents (
    id INTEGER PRIMARY KEY,
    file_name TEXT NOT NULL,
    file_hash TEXT NOT NULL,
    revision INTEGER NOT NULL DEFAULT 1,
    product_name TEXT, product_name_status TEXT,
    recommended_use TEXT, use_restrictions TEXT,
    supplier_name TEXT, supplier_address TEXT, supplier_phone TEXT,
    signal_word TEXT, signal_word_status TEXT,
    model_name TEXT NOT NULL,
    raw_json TEXT NOT NULL,
    rule_json TEXT,
    extracted_at TEXT NOT NULL,
    UNIQUE (file_hash, revision, model_name)
);

CREATE TABLE IF NOT EXISTS msds_ingredients (
    id INTEGER PRIMARY KEY,
    document_id INTEGER NOT NULL REFERENCES msds_documents(id),
    seq INTEGER NOT NULL,
    chemical_name TEXT, cas_number TEXT, ke_number TEXT, content TEXT,
    is_substitute_data INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS msds_classifications (
    id INTEGER PRIMARY KEY,
    document_id INTEGER NOT NULL REFERENCES msds_documents(id),
    hazard_class TEXT, category TEXT
);

CREATE TABLE IF NOT EXISTS msds_hazard_statements (
    id INTEGER PRIMARY KEY,
    document_id INTEGER NOT NULL REFERENCES msds_documents(id),
    code TEXT, text TEXT
);

CREATE TABLE IF NOT EXISTS msds_reviews (
    id INTEGER PRIMARY KEY,
    document_id INTEGER NOT NULL REFERENCES msds_documents(id),
    field_path TEXT NOT NULL,
    extracted_value TEXT, confirmed_value TEXT,
    review_status TEXT, reason_code TEXT,
    confirmed_at TEXT
);
"""


# 화면이 읽기 전용으로 보여 주는 표. 봉인 문서를 걸러야 하므로 작업 표는 넣지 않는다
DATA_TABLES = ("msds_documents", "msds_ingredients", "msds_classifications",
               "msds_hazard_statements", "msds_reviews")
_ready: set[Path] = set()  # 이 프로세스가 표를 이미 만든 DB
_ready_lock = threading.Lock()


# ---------------------------------------------------------------- 연결
def connect(db_path: str | Path) -> Connection:
    """자동 커밋 연결. 문장 하나는 바로 저장되고, 여러 문장을 묶을 때만 transaction()을 쓴다."""
    path = Path(db_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), timeout=30, isolation_level=None)  # timeout: 다른 연결이 쓰는 동안 기다린다
    conn.execute("PRAGMA foreign_keys = ON")
    conn.row_factory = sqlite3.Row
    return conn


def init_db(conn: Connection) -> None:
    conn.executescript(SCHEMA_SQL)


def open_db(db_path: str | Path, *more_sql: str) -> Connection:
    """연결하고, 이 프로세스에서 처음 여는 DB면 표를 만든다(more_sql은 5개 표 뒤에 실행). 실행 중에 파일을 지웠으면 다시 만든다."""
    path = Path(db_path).resolve()
    with _ready_lock:
        fresh = path not in _ready or not path.exists()
        conn = connect(path)
        if fresh:
            try:
                init_db(conn)
                for sql in more_sql:
                    conn.executescript(sql)
            except BaseException:
                conn.close()
                raise
            _ready.add(path)
    return conn


# ---------------------------------------------------------------- 저장
def _next_revision(conn: Connection, file_hash: str, model_name: str) -> int:
    row = conn.execute(
        "SELECT COALESCE(MAX(revision), 0) AS last FROM msds_documents WHERE file_hash = ? AND model_name = ?",
        (file_hash, model_name),
    ).fetchone()
    return row["last"] + 1


@contextmanager
def transaction(conn: Connection) -> Iterator[None]:
    """쓰기 잠금을 먼저 잡는 트랜잭션. 읽은 값으로 쓸 값을 정할 때(revision) 사이에 다른 저장이 끼어들지 못한다.
    예외가 나면 전부 롤백한다."""
    conn.execute("BEGIN IMMEDIATE")
    with conn:  # 끝나면 커밋, 예외가 나면 롤백
        yield


def save_extraction(
    conn: Connection,
    pdf_path: str | Path,
    model_name: str,
    raw_output: str,
    parsed: Optional[dict[str, Any]],
    rule_result: Optional[dict[str, Any]],
) -> int:
    """추출 결과 1건을 트랜잭션 하나로 저장한다. 중간에 예외가 나면 문서 행을 포함해 전부 롤백된다."""
    file_hash = hash_file(pdf_path)
    with transaction(conn):
        return insert_extraction(conn, Path(pdf_path).name, file_hash, model_name, raw_output, parsed, rule_result)


def hash_file(path: str | Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def insert_extraction(
    conn: Connection,
    file_name: str,
    file_hash: str,
    model_name: str,
    raw_output: str,
    parsed: Optional[dict[str, Any]],
    rule_result: Optional[dict[str, Any]],
) -> int:
    """추출 결과 1건을 테이블 4개에 넣는다. parsed가 None이면 문서 행만 넣는다.
    커밋하지 않는다 — transaction() 안에서 부른다."""
    extracted_at = datetime.now(timezone.utc).isoformat()
    revision = _next_revision(conn, file_hash, model_name)

    product_name = product_name_status = None
    recommended_use = use_restrictions = None
    supplier_name = supplier_address = supplier_phone = None
    signal_word = signal_word_status = None
    if parsed is not None:
        pn = parsed.get("product_name") or {}
        product_name, product_name_status = pn.get("value"), pn.get("source_status")
        recommended_use = (parsed.get("recommended_use") or {}).get("value")
        use_restrictions = (parsed.get("use_restrictions") or {}).get("value")
        supplier = parsed.get("supplier") or {}
        supplier_name = supplier.get("company_name")
        supplier_address = supplier.get("address")
        supplier_phone = supplier.get("emergency_phone")
        sw = parsed.get("signal_word") or {}
        signal_word, signal_word_status = sw.get("value"), sw.get("source_status")

    rule_json = json.dumps(rule_result, ensure_ascii=False) if rule_result is not None else None

    document_id = conn.execute(
        """
        INSERT INTO msds_documents (
            file_name, file_hash, revision,
            product_name, product_name_status,
            recommended_use, use_restrictions,
            supplier_name, supplier_address, supplier_phone,
            signal_word, signal_word_status,
            model_name, raw_json, rule_json, extracted_at
        ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
        RETURNING id
        """,
        (
            file_name, file_hash, revision,
            product_name, product_name_status,
            recommended_use, use_restrictions,
            supplier_name, supplier_address, supplier_phone,
            signal_word, signal_word_status,
            model_name, raw_output, rule_json, extracted_at,
        ),
    ).fetchone()["id"]

    if parsed is not None:
        for i, ing in enumerate(parsed.get("ingredients") or []):
            conn.execute(
                """
                INSERT INTO msds_ingredients (
                    document_id, seq, chemical_name, cas_number, ke_number, content, is_substitute_data
                ) VALUES (?,?,?,?,?,?,?)
                """,
                (
                    document_id, i + 1,
                    ing.get("chemical_name"), ing.get("cas_number"), ing.get("ke_number"), ing.get("content"),
                    1 if ing.get("is_substitute_data") else 0,
                ),
            )
        for c in parsed.get("ghs_classification") or []:
            conn.execute(
                "INSERT INTO msds_classifications (document_id, hazard_class, category) VALUES (?,?,?)",
                (document_id, c.get("hazard_class"), c.get("category")),
            )
        for hs in parsed.get("hazard_statements") or []:
            conn.execute(
                "INSERT INTO msds_hazard_statements (document_id, code, text) VALUES (?,?,?)",
                (document_id, hs.get("code"), hs.get("text")),
            )

    return document_id


def insert_confirmation(
    conn: Connection,
    document_id: int,
    field_path: str,
    extracted_value: Any,
    confirmed_value: Any,
    review_status: Optional[str],
    reason_code: Optional[str],
    confirmed_at: Optional[str] = None,
) -> int:
    """사람이 확정·수정한 값 1행을 msds_reviews에 넣는다. 커밋하지 않는다 — 한 번에 저장할 행을 transaction() 하나로 묶는다.
    confirmed_at을 주면 그 값을 쓴다 — 한 번 저장한 여러 행을 같은 시각으로 묶어 "마지막 저장분"을 다시 읽기 위해서."""

    def _ser(v: Any) -> Optional[str]:
        if v is None or isinstance(v, str):
            return v
        return json.dumps(v, ensure_ascii=False)

    confirmed_at = confirmed_at or datetime.now(timezone.utc).isoformat()
    return conn.execute(
        """
        INSERT INTO msds_reviews (
            document_id, field_path, extracted_value, confirmed_value,
            review_status, reason_code, confirmed_at
        ) VALUES (?,?,?,?,?,?,?)
        RETURNING id
        """,
        (document_id, field_path, _ser(extracted_value), _ser(confirmed_value), review_status, reason_code, confirmed_at),
    ).fetchone()["id"]


def save_confirmation(conn: Connection, *args: Any, **kwargs: Any) -> int:
    """확정값 1행만 저장한다(insert_confirmation + 커밋)."""
    with transaction(conn):
        return insert_confirmation(conn, *args, **kwargs)


# ---------------------------------------------------------------- 조회
def list_documents(conn: Connection) -> list[dict[str, Any]]:
    """파일명·제품명·모델·revision 목록. 나중에 GET /documents가 호출할 자리."""
    rows = conn.execute(
        """
        SELECT id, file_name, model_name, revision, product_name, product_name_status,
               signal_word, extracted_at
        FROM msds_documents
        ORDER BY id
        """
    ).fetchall()
    return [dict(r) for r in rows]


def get_document(conn: Connection, document_id: int) -> Optional[dict[str, Any]]:
    """문서 1건의 모든 열."""
    row = conn.execute("SELECT * FROM msds_documents WHERE id = ?", (document_id,)).fetchone()
    return dict(row) if row else None


def all_documents(conn: Connection) -> list[dict[str, Any]]:
    """모든 문서의 모든 열(최근 저장 순)."""
    return [dict(r) for r in conn.execute("SELECT * FROM msds_documents ORDER BY id DESC")]


def child_rows(conn: Connection, table: str, document_id: int) -> list[dict[str, Any]]:
    """문서 1건에 딸린 행(저장한 순서)."""
    if table not in DATA_TABLES[1:]:
        raise ValueError(f"문서에 딸린 표가 아닙니다: {table}")
    order = "seq" if table == "msds_ingredients" else "id"
    return [dict(r) for r in conn.execute(f"SELECT * FROM {table} WHERE document_id = ? ORDER BY {order}", (document_id,))]


def count_rows(conn: Connection, table: str, blocked: list[str]) -> int:
    """표의 행 수. blocked(파일 해시)에 든 문서의 행은 세지 않는다."""
    source, where = _visible(table, blocked)
    return conn.execute(f"SELECT COUNT(*) AS n FROM {source}{where}", blocked).fetchone()["n"]


def page_rows(conn: Connection, table: str, blocked: list[str], limit: int, offset: int) -> list[dict[str, Any]]:
    """표의 행을 최근 순으로 잘라 준다. blocked에 든 문서의 행은 빠진다."""
    source, where = _visible(table, blocked)
    return [dict(r) for r in conn.execute(f"SELECT t.* FROM {source}{where} ORDER BY t.id DESC LIMIT ? OFFSET ?",
                                          [*blocked, limit, offset])]


def _visible(table: str, blocked: list[str]) -> tuple[str, str]:
    if table not in DATA_TABLES:
        raise ValueError(f"볼 수 없는 표: {table}")
    is_document = table == "msds_documents"
    source = "msds_documents AS t" if is_document else f"{table} AS t JOIN msds_documents AS d ON t.document_id = d.id"
    where = f" WHERE {'t' if is_document else 'd'}.file_hash NOT IN ({','.join('?' for _ in blocked)})" if blocked else ""
    return source, where


def columns(conn: Connection, table: str) -> list[dict[str, str]]:
    """표의 열 이름과 자료형(정의한 순서)."""
    if table not in DATA_TABLES:
        raise ValueError(f"볼 수 없는 표: {table}")
    return [{"name": r["name"], "type": r["type"]} for r in conn.execute(f"PRAGMA table_info({table})")]
