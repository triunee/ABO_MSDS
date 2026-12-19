"""
[김건하] PDF 추출 결과 DB 적재. 기본은 SQLite이고, 주소를 주면 PostgreSQL을 쓴다(개인 확장). 테이블 스키마는 동결 — 열·테이블 추가/변경 금지
(작업지시서 "PDF → SQLite 적재 → JSON 출력" 3절 참고). 개인 확장으로 추가한 작업 표는 app/jobs.py에 따로 있다.

두 DB의 차이(연결 · 자리표시자 · 자동 번호 · 잠금 · 열 목록)는 _Sqlite와 _Postgres 안에만 둔다. SQL은 자리표시자를 ?로 쓰고,
행은 열 이름으로 읽는다. 여러 문장을 함께 저장할 때는 `with conn:`이 아니라 transaction(conn)을 쓴다.
"""
from __future__ import annotations

import hashlib
import json
import logging
import re
import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, ContextManager, Iterator, Optional, Union

try:
    import psycopg
    from psycopg.rows import dict_row
except ImportError:  # SQLite만 쓰면 없어도 된다
    psycopg = None

Error = (sqlite3.Error, *([psycopg.Error] if psycopg else []))  # `except Error`로 쓴다. 다른 예외와 함께면 (X, *Error)
Unavailable = (sqlite3.OperationalError, *([psycopg.OperationalError] if psycopg else []))  # 연결 끊김 · 잠금 대기 초과
Target = Union[str, Path]  # SQLite 파일 경로 또는 postgresql:// 주소
CONNECT_TIMEOUT = 5  # 초. PostgreSQL이 꺼져 있을 때 요청이 오래 매달리지 않게

log = logging.getLogger("msds.db")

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
_ready: set[Target] = set()  # 이 프로세스가 표를 이미 만든 DB
_ready_lock = threading.Lock()


# ---------------------------------------------------------------- 연결
_NOT_STORABLE = re.compile("[\x00\ud800-\udfff]")


def storable(value: Any) -> Any:
    """DB에 넣을 수 없는 글자를 �로 바꾼다. NUL은 PostgreSQL이, 짝 없는 서로게이트는 두 DB 모두 거부한다.
    그대로 두면 저장이 실패해 추론을 다시 하고 모델 원본도 잃는다."""
    if isinstance(value, dict):
        return {key: storable(v) for key, v in value.items()}
    if isinstance(value, list):
        return [storable(v) for v in value]
    if isinstance(value, str) and _NOT_STORABLE.search(value):
        log.warning("저장할 수 없는 글자를 바꿔 저장합니다(%d개).", len(_NOT_STORABLE.findall(value)))
        return _NOT_STORABLE.sub("\ufffd", value)
    return value


class _Sqlite(sqlite3.Connection):
    def execute(self, sql: str, args: Any = ()) -> sqlite3.Cursor:
        return super().execute(sql, [storable(a) for a in args])

    @contextmanager
    def transaction(self) -> Iterator[None]:
        self.execute("BEGIN IMMEDIATE")  # 쓰기 잠금을 먼저 잡는다 — 읽은 값으로 쓸 값을 정할 때 다른 저장이 끼어들지 못한다
        with self:  # 끝나면 커밋, 예외가 나면 롤백
            yield

    def lock(self, key: str) -> None:
        """transaction()이 이미 DB 전체의 쓰기 잠금을 잡았다."""

    def create(self, scripts: tuple[str, ...]) -> None:
        for sql in scripts:
            self.executescript(sql)

    def columns(self, table: str) -> list[dict[str, str]]:
        return [{"name": r["name"], "type": r["type"]} for r in self.execute(f"PRAGMA table_info({table})")]


class _Postgres:
    """psycopg 연결을 _Sqlite와 같은 모양으로 감싼다. 자동 커밋이라 조회만 하고 트랜잭션을 열어 두는 일이 없다."""

    def __init__(self, url: str):
        if psycopg is None:
            raise RuntimeError("PostgreSQL을 쓰려면 psycopg가 필요합니다: pip install -r requirements-cpu.txt")
        self._conn = psycopg.connect(url, autocommit=True, row_factory=dict_row, connect_timeout=CONNECT_TIMEOUT)

    def execute(self, sql: str, args: Any = ()) -> Any:
        return self._conn.execute(sql.replace("?", "%s"), [storable(a) for a in args])

    def transaction(self) -> ContextManager[Any]:
        return self._conn.transaction()

    def lock(self, key: str) -> None:
        """같은 key를 쓰는 다른 트랜잭션이 끝날 때까지 기다린다. 이 트랜잭션이 끝나면 풀린다."""
        self.execute("SELECT pg_advisory_xact_lock(hashtextextended(?, 0))", (key,))

    def create(self, scripts: tuple[str, ...]) -> None:
        with self.transaction():  # 동시에 만들면 IF NOT EXISTS여도 오류가 난다 → 한 번에 하나씩
            self.lock("msds 표 만들기")
            for sql in scripts:
                self._conn.execute(sql.replace("id INTEGER PRIMARY KEY", "id INTEGER GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY"))

    def columns(self, table: str) -> list[dict[str, str]]:
        return [{"name": r["column_name"], "type": r["data_type"].upper()} for r in self.execute(
            "SELECT column_name, data_type FROM information_schema.columns "
            "WHERE table_schema = current_schema() AND table_name = ? ORDER BY ordinal_position", (table,))]

    def close(self) -> None:
        self._conn.close()


Connection = Union[_Sqlite, _Postgres]


def _is_postgres(target: Target) -> bool:
    return isinstance(target, str) and target.startswith("postgresql://")


def connect(target: Target) -> Connection:
    """자동 커밋 연결. 문장 하나는 바로 저장되고, 여러 문장을 묶을 때만 transaction()을 쓴다."""
    if _is_postgres(target):
        return _Postgres(target)
    path = Path(target)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), timeout=30, isolation_level=None, factory=_Sqlite)  # timeout: 다른 연결이 쓰는 동안 기다린다
    conn.execute("PRAGMA foreign_keys = ON")
    conn.row_factory = sqlite3.Row
    return conn


def init_db(conn: Connection) -> None:
    conn.create((SCHEMA_SQL,))


def open_db(target: Target, *more_sql: str) -> Connection:
    """연결하고, 이 프로세스에서 처음 여는 DB면 표를 만든다(more_sql은 5개 표 뒤에 실행). 실행 중에 파일을 지웠으면 다시 만든다."""
    if not _is_postgres(target):
        target = Path(target).resolve()
    with _ready_lock:
        fresh = target not in _ready or (isinstance(target, Path) and not target.exists())
        if fresh:
            conn = connect(target)
            try:
                conn.create((SCHEMA_SQL, *more_sql))
            except BaseException:
                conn.close()
                raise
            _ready.add(target)
            return conn
    return connect(target)


# ---------------------------------------------------------------- 저장
def _next_revision(conn: Connection, file_hash: str, model_name: str) -> int:
    row = conn.execute(
        "SELECT COALESCE(MAX(revision), 0) AS last FROM msds_documents WHERE file_hash = ? AND model_name = ?",
        (file_hash, model_name),
    ).fetchone()
    return row["last"] + 1


@contextmanager
def transaction(conn: Connection) -> Iterator[None]:
    """안의 문장을 전부 저장하거나 전부 취소한다."""
    with conn.transaction():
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
    conn.lock(f"{file_hash}|{model_name}")  # 같은 문서를 동시에 저장해도 개정 번호가 겹치지 않게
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
    return conn.columns(table)
