"""추출 작업 기록(extraction_jobs) — 접수한 작업이 사라지거나 결과가 두 번 저장되지 않게 한다.

plan 7절의 5개 테이블은 그대로 두고 표 하나를 추가한 개인 확장이다(report/decisions.md 2026-12-19).

상태: queued → running → succeeded | failed. running 중 워커가 사라지면 queued로 돌아간다.
- submit   같은 파일 · 같은 모델의 진행 중 작업은 하나만(부분 UNIQUE 인덱스)
- claim    queued일 때만 잡고 attempt를 1 올린다. 같은 작업을 둘이 잡을 수 없다
- retry_or_fail  일시적일 수 있는 오류면 다시 대기로, 시도를 다 썼으면 실패로
- keep_alive  처리하는 동안 lease_until을 미룬다. 멈추면 recover_expired가 다시 대기로 돌린다
- finish   attempt가 내 번호와 같을 때만 끝낸다. 늦게 돌아온 처리는 JobLost
시각은 자릿수를 고정한 UTC 문자열이라 문자열로 비교할 수 있다.
"""
from __future__ import annotations

import sqlite3
import threading
import uuid
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Iterator, Optional

from app.settings import lease_seconds

JOBS_SQL = """
CREATE TABLE IF NOT EXISTS extraction_jobs (
    id TEXT PRIMARY KEY,
    file_name TEXT NOT NULL,
    file_hash TEXT NOT NULL,
    model_name TEXT NOT NULL,
    status TEXT NOT NULL,
    attempt INTEGER NOT NULL DEFAULT 0,
    lease_until TEXT,
    document_id INTEGER REFERENCES msds_documents(id),
    error_code TEXT, error_detail TEXT,
    created_at TEXT NOT NULL, started_at TEXT, finished_at TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS extraction_jobs_active
    ON extraction_jobs (file_hash, model_name) WHERE status IN ('queued', 'running');
"""
MAX_ATTEMPTS = 2
LEASE_SECONDS = lease_seconds()
HEARTBEAT_SECONDS = LEASE_SECONDS / 4
# error_code — Rule Engine의 사유 코드(NOT_FOUND 등)와 다른 값이다
# 다시 해도 같은 결과라 바로 실패
FILE_INVALID = "FILE_INVALID"                      # 업로드 파일이 없거나 내용이 바뀜
TEXT_EXTRACTION_FAILED = "TEXT_EXTRACTION_FAILED"  # 1~3항 텍스트를 뽑지 못함
INVALID_OUTPUT = "INVALID_OUTPUT"                  # 모델 출력을 화면에 보일 수 없음. 원본은 DB에 저장하고 document_id도 남긴다
# 일시적일 수 있어 MAX_ATTEMPTS까지 다시 시도
TIMEOUT = "TIMEOUT"                  # 제한 시간 초과
INFERENCE_ERROR = "INFERENCE_ERROR"  # 추론 실패
INTERNAL_ERROR = "INTERNAL_ERROR"    # 저장 실패 등 예상하지 못한 오류
WORKER_LOST = "WORKER_LOST"          # 처리하던 프로세스가 사라짐
MESSAGES = {
    FILE_INVALID: "업로드한 파일을 읽을 수 없습니다. 다시 올려 주세요.",
    TEXT_EXTRACTION_FAILED: "1~3항 텍스트를 뽑지 못했습니다.",
    INVALID_OUTPUT: "모델 출력이 올바른 JSON이 아닙니다. 원본 출력은 저장했습니다.",
    TIMEOUT: "추출 시간이 초과됐습니다.",
    INFERENCE_ERROR: "추론 중 오류가 났습니다.",
    INTERNAL_ERROR: "처리 중 오류가 났습니다.",
    WORKER_LOST: "처리하던 워커가 중단됐습니다.",
}


class JobLost(RuntimeError):
    """이 작업은 이미 다른 시도로 넘어갔거나 끝났다. 결과를 저장하면 안 된다."""


def init_jobs(conn: sqlite3.Connection) -> None:
    conn.executescript(JOBS_SQL)


def _time(seconds_later: float = 0) -> str:
    return (datetime.now(timezone.utc) + timedelta(seconds=seconds_later)).isoformat(timespec="milliseconds")


def get(conn: sqlite3.Connection, job_id: str) -> Optional[dict[str, Any]]:
    row = conn.execute("SELECT * FROM extraction_jobs WHERE id = ?", (job_id,)).fetchone()
    return dict(row) if row else None


def submit(conn: sqlite3.Connection, file_name: str, file_hash: str, model_name: str) -> tuple[dict[str, Any], bool]:
    """작업을 접수한다. → (작업, 새로 만들었는지). 같은 파일 · 같은 모델이 진행 중이면 그 작업을 돌려준다."""
    while True:
        job_id = str(uuid.uuid4())
        with conn:
            created = conn.execute(
                "INSERT INTO extraction_jobs (id, file_name, file_hash, model_name, status, created_at) "
                "VALUES (?, ?, ?, ?, 'queued', ?) ON CONFLICT DO NOTHING",
                (job_id, file_name, file_hash, model_name, _time())).rowcount == 1
        if created:
            return get(conn, job_id), True
        row = conn.execute("SELECT * FROM extraction_jobs WHERE file_hash = ? AND model_name = ? "
                           "AND status IN ('queued', 'running')", (file_hash, model_name)).fetchone()
        if row:
            return dict(row), False
        # 그 사이에 앞 작업이 끝났다 → 다시 접수


def claim(conn: sqlite3.Connection, job_id: str) -> Optional[int]:
    """대기 중인 작업을 잡는다. → 시도 번호. 이미 다른 쪽이 잡았거나 끝났으면 None."""
    with conn:
        rows = conn.execute(
            "UPDATE extraction_jobs SET status = 'running', attempt = attempt + 1, started_at = ?, lease_until = ? "
            "WHERE id = ? AND status = 'queued' RETURNING attempt",
            (_time(), _time(LEASE_SECONDS), job_id)).fetchall()
    return rows[0]["attempt"] if rows else None


def renew(conn: sqlite3.Connection, job_id: str, attempt: int) -> bool:
    """아직 처리 중이라고 알린다. 이미 넘어간 작업이면 False."""
    with conn:
        return conn.execute("UPDATE extraction_jobs SET lease_until = ? WHERE id = ? AND attempt = ? AND status = 'running'",
                            (_time(LEASE_SECONDS), job_id, attempt)).rowcount == 1


@contextmanager
def keep_alive(connect: Callable[[], sqlite3.Connection], job_id: str, attempt: int) -> Iterator[None]:
    """처리하는 동안 다른 스레드에서 renew를 부른다(추론이 끝날 때까지 본 스레드는 막혀 있다)."""
    stop = threading.Event()

    def beat() -> None:
        while not stop.wait(HEARTBEAT_SECONDS):
            try:
                conn = connect()
                try:
                    if not renew(conn, job_id, attempt):
                        return
                finally:
                    conn.close()
            except sqlite3.Error:
                continue  # 잠깐 잠겨 있으면 다음 차례에 다시 한다(기한까지 여러 번 남아 있다)

    thread = threading.Thread(target=beat, name=f"job-{job_id[:8]}", daemon=True)
    thread.start()
    try:
        yield
    finally:
        stop.set()
        thread.join()


def finish(conn: sqlite3.Connection, job_id: str, attempt: int, document_id: Optional[int] = None,
           error_code: Optional[str] = None, error_detail: Optional[str] = None) -> None:
    """작업을 끝낸다. error_code가 없으면 succeeded. **커밋하지 않는다** — 결과 저장과 같은 트랜잭션에서 부른다.
    내 시도가 아니면 JobLost(부른 쪽의 트랜잭션이 통째로 취소된다)."""
    done = conn.execute(
        "UPDATE extraction_jobs SET status = ?, document_id = ?, error_code = ?, error_detail = ?, finished_at = ?, "
        "lease_until = NULL WHERE id = ? AND attempt = ? AND status = 'running'",
        ("failed" if error_code else "succeeded", document_id, error_code, error_detail and error_detail[:500], _time(),
         job_id, attempt)).rowcount
    if done != 1:
        raise JobLost(f"작업 {job_id}의 {attempt}번째 시도는 더 이상 유효하지 않습니다.")


def fail(conn: sqlite3.Connection, job_id: str, attempt: int, error_code: str, error_detail: str) -> None:
    """결과 없이 실패로 끝낸다."""
    with conn:
        finish(conn, job_id, attempt, error_code=error_code, error_detail=error_detail)


def retry_or_fail(conn: sqlite3.Connection, job_id: str, attempt: int, error_code: str, error_detail: str) -> None:
    """일시적일 수 있는 오류. 시도가 남았으면 대기로 돌리고(사유는 남긴다), 다 썼으면 실패로 끝낸다."""
    if attempt >= MAX_ATTEMPTS:
        return fail(conn, job_id, attempt, error_code, error_detail)
    with conn:
        if conn.execute("UPDATE extraction_jobs SET status = 'queued', lease_until = NULL, error_code = ?, error_detail = ? "
                        "WHERE id = ? AND attempt = ? AND status = 'running'",
                        (error_code, error_detail[:500], job_id, attempt)).rowcount != 1:
            raise JobLost(f"작업 {job_id}의 {attempt}번째 시도는 더 이상 유효하지 않습니다.")


def queued_ids(conn: sqlite3.Connection) -> list[str]:
    return [row["id"] for row in conn.execute("SELECT id FROM extraction_jobs WHERE status = 'queued' ORDER BY created_at, id")]


def ahead(conn: sqlite3.Connection, job: dict[str, Any]) -> int:
    """이 작업보다 먼저 접수돼 아직 끝나지 않은 작업 수."""
    return conn.execute("SELECT COUNT(*) FROM extraction_jobs WHERE status IN ('queued', 'running') "
                        "AND (created_at < ? OR (created_at = ? AND id < ?))",
                        (job["created_at"], job["created_at"], job["id"])).fetchone()[0]


def to_show(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    """화면에 보일 작업(최근 접수 순): 진행 중인 작업과, 하루 안에 실패했고 같은 파일 · 모델로 다시 접수하지 않은 작업."""
    return [dict(row) for row in conn.execute(
        "SELECT * FROM extraction_jobs AS j WHERE status IN ('queued', 'running') OR (status = 'failed' AND finished_at > ? "
        "AND NOT EXISTS (SELECT 1 FROM extraction_jobs AS n WHERE n.file_hash = j.file_hash AND n.model_name = j.model_name "
        "AND n.created_at > j.created_at)) ORDER BY created_at DESC, id", (_time(-24 * 3600),))]


def recover_expired(conn: sqlite3.Connection) -> None:
    """기한이 지난 running 작업을 다시 대기로 돌린다. 시도를 다 썼으면 실패로 끝낸다."""
    now = _time()
    with conn:
        conn.execute("UPDATE extraction_jobs SET status = 'failed', error_code = ?, error_detail = ?, finished_at = ?, "
                     "lease_until = NULL WHERE status = 'running' AND lease_until < ? AND attempt >= ?",
                     (WORKER_LOST, f"처리하던 프로세스가 {MAX_ATTEMPTS}번 중단됐습니다.", now, now, MAX_ATTEMPTS))
        conn.execute("UPDATE extraction_jobs SET status = 'queued', lease_until = NULL "
                     "WHERE status = 'running' AND lease_until < ?", (now,))
