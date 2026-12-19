"""추출 워커 — 큐에서 작업을 하나씩 꺼내 추론하고 저장한다. 모델은 이 프로세스에 한 번만 올린다.

  python3 -m app.worker                                             # 실제 모델(GPU)
  MSDS_BACKEND=fake MSDS_DATA_DIR=data/db/fake python3 -m app.worker   # 가짜 모델(맥)

API(python3 -m app.main serve)와 같은 저장 폴더를 보는 곳에서 같은 MSDS_DATA_DIR · MSDS_DATABASE_URL · MSDS_REDIS_URL로 켠다.

RQ의 SimpleWorker를 쓴다. 기본 Worker는 작업마다 프로세스를 새로 만들어(fork) 모델을 매번 다시 올려야 한다.
SimpleWorker에는 작업 중 생존 신호와 중단된 작업의 빠른 복구가 없어서 아래 감시 스레드와 app/jobs.py가 맡는다.

감시 스레드가 하는 일(기본 15초마다)
- 워커가 살아 있다고 Redis에 알린다
- 기한이 지난 작업을 대기로 돌리고, 대기 중인데 큐에 없는 작업을 다시 넣는다
- 작업 제한 시간을 60초 넘겨도 멈춰 있으면(추론이 GPU 안에서 멈춘 경우) 프로세스를 끝낸다.
  작업은 다음에 켜진 워커가 이어받는다. 자동으로 다시 켜는 것은 실행 환경이 맡는다
"""
from __future__ import annotations

import logging
import os
import sys
import threading
import time
import uuid
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from redis import Redis  # noqa: E402
from redis.exceptions import RedisError  # noqa: E402
from rq import SimpleWorker  # noqa: E402
from rq.serializers import JSONSerializer  # noqa: E402
from rq.timeouts import JobTimeoutException  # noqa: E402

from app import job_queue, jobs, main as server  # noqa: E402
from app.backends import Backend, get_backend  # noqa: E402
from app.db import Error, hash_file  # noqa: E402
from app.settings import database_url, job_timeout  # noqa: E402

log = logging.getLogger("msds.worker")
HARD_LIMIT_MARGIN = 60
_deadline: Optional[float] = None  # 처리 중인 작업을 포기할 시각(time.monotonic)


# ---------------------------------------------------------------- 작업 1건
def run(job_id: str) -> None:
    """큐가 부르는 함수. 결과와 실패 사유는 모두 DB에 남긴다."""
    global _deadline
    try:
        with closing(server.db()) as conn:
            job = jobs.get(conn, job_id)
            attempt = jobs.claim(conn, job_id) if job else None
        if attempt is None:
            log.info("작업 %s는 이미 처리했거나 없는 작업이라 건너뜁니다.", job_id)
            return
        log.info("작업 %s 시작(%s, %d번째)", job_id, job["file_name"], attempt)
        _deadline = time.monotonic() + job_timeout() + HARD_LIMIT_MARGIN
        try:
            process_job(job, attempt, get_backend())
        finally:
            _deadline = None
        with closing(server.db()) as conn:
            status = jobs.get(conn, job_id)["status"]
    except Error as issue:  # 작업은 DB에 그대로 있다. 대기 중이면 감시 스레드가 큐에 다시 넣고, 처리 중이면 기한이 지난 뒤 되돌린다
        log.error("DB 오류로 작업 %s를 마치지 못했습니다: %s", job_id, issue)
        return
    log.info("작업 %s → %s", job_id, status)
    if status == "queued":
        job_queue.try_send(job_id)


def process_job(job: dict, attempt: int, backend: Backend) -> None:
    """잡은 작업 1건: 파일 확인 → 텍스트 → 추론 → 저장 + 작업 완료. 실패하면 사유를 남긴다.
    DB 연결은 쓸 때마다 새로 연다 — 추론하는 동안 DB가 재시작돼도 결과를 저장할 수 있게."""
    ref = (job["id"], attempt)

    def record(how, code: str, detail: str) -> None:
        with closing(server.db()) as conn:
            how(conn, *ref, code, detail)

    code = jobs.INTERNAL_ERROR
    try:
        with jobs.keep_alive(server.db, *ref):
            pdf_path = server.upload_path(job["file_hash"], job["file_name"])
            if not (pdf_path.is_file() and hash_file(pdf_path) == job["file_hash"]):
                return record(jobs.fail, jobs.FILE_INVALID, f"{pdf_path.name}: 파일이 없거나 올린 내용과 다름")
            text, reason = server.get_text(pdf_path, None)
            if text is None:
                return record(jobs.fail, jobs.TEXT_EXTRACTION_FAILED, reason or "")
            code = jobs.INFERENCE_ERROR
            out = backend.predict(text, job["model_name"])
            code = jobs.INTERNAL_ERROR
            with closing(server.db()) as conn:
                server.ingest(conn, pdf_path, job["model_name"], out["raw"], text, pdf_path.stem, {
                    "origin": "upload", "backend": backend.name, "job_id": job["id"],
                    "seconds": out["seconds"], "input_tokens": out["input_tokens"],
                    "output_tokens": out["output_tokens"], "hit_max_new_tokens": out["hit_max_new_tokens"],
                    "prompt_version": out["prompt_version"], "base": out["base"], "adapter": out["adapter"],
                    "fewshot_doc_ids": out["fewshot_doc_ids"], "generated_at": datetime.now(timezone.utc).isoformat()}, job=ref)
    except jobs.JobLost as issue:
        log.warning("결과를 버립니다: %s", issue)
    except Exception as issue:  # noqa: BLE001 — 어떤 오류든 사유를 남기고 다음 작업으로 간다
        log.exception("작업 %s 실패", job["id"])
        try:
            record(jobs.retry_or_fail, jobs.TIMEOUT if isinstance(issue, JobTimeoutException) else code,
                   f"{type(issue).__name__}: {issue}")
        except jobs.JobLost as lost:
            log.warning("이미 끝났거나 넘어간 작업입니다: %s", lost)


# ---------------------------------------------------------------- 감시 스레드
def sweep(connection: Redis) -> list[str]:
    """중단된 작업을 되돌리고, 대기 중인데 큐에 없는 작업을 다시 넣는다. → 다시 넣은 작업 번호"""
    conn = server.db()
    try:
        jobs.recover_expired(conn)
        waiting = jobs.queued_ids(conn)
    finally:
        conn.close()
    missing = [job_id for job_id in waiting if job_id not in job_queue.waiting_ids(connection)] if waiting else []
    for job_id in missing:
        log.info("큐에 없는 대기 작업을 다시 넣습니다: %s", job_id)
        job_queue.send(connection, job_id)
    return missing


class Watcher(threading.Thread):
    def __init__(self, name: str):
        super().__init__(name="watcher", daemon=True)
        self.worker_name, self.state = name, "loading"
        self.stopped, self.wake = False, threading.Event()

    def ready(self) -> None:
        self.state = "ready"
        self.wake.set()  # 다음 차례를 기다리지 않고 바로 알리고, 밀린 작업을 큐에 넣는다

    def run(self) -> None:
        connection = job_queue.connect()
        while True:
            if _deadline is not None and time.monotonic() > _deadline:
                log.error("작업이 제한 시간을 크게 넘겨 멈춰 있습니다. 워커를 끝냅니다.")
                logging.shutdown()
                os._exit(1)
            try:
                job_queue.report_worker(connection, self.worker_name, self.state)
                if self.state == "ready":
                    sweep(connection)
            except (RedisError, *Error) as issue:
                log.warning("감시 중 오류(다음 차례에 다시 합니다): %s", issue)
            self.wake.wait(min(jobs.HEARTBEAT_SECONDS, job_queue.WORKER_TTL / 3))
            self.wake.clear()
            if self.stopped:
                return

    def stop(self) -> None:
        self.stopped = True
        self.wake.set()
        self.join(timeout=5)
        try:
            job_queue.forget_worker(job_queue.connect(), self.worker_name)
        except RedisError:
            pass


# ---------------------------------------------------------------- 실행
class ExtractWorker(SimpleWorker):
    def execute_job(self, job, queue):
        job.timeout = job_timeout()  # 제한 시간은 접수한 서버가 아니라 이 워커의 설정을 따른다
        return super().execute_job(job, queue)


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
    name = f"{os.uname().nodename}-{os.getpid()}-{uuid.uuid4().hex[:6]}"
    try:
        backend = get_backend()
        watcher = Watcher(name)
        watcher.start()
        log.info("추론 백엔드: %s · 저장 폴더: %s · DB: %s · 모델을 올리는 중…", backend.name, server.DB_DIR,
                 database_url() or "SQLite")
        t0 = time.perf_counter()
        backend.load()
    except RuntimeError as issue:  # 작업을 받지 않고 끝낸다 — 대기 중인 작업은 그대로 남는다
        log.error("모델을 올리지 못했습니다: %s", issue)
        return 1
    log.info("모델 준비 완료 %.1f초", time.perf_counter() - t0)
    watcher.ready()
    try:
        while True:
            try:
                connection = job_queue.connect(timeout=None)
                ExtractWorker([job_queue.queue(connection)], connection=connection, serializer=JSONSerializer).work(
                    logging_level="WARNING")
                return 0  # 종료 신호(SIGTERM · Ctrl+C): 하던 작업을 마치고 끝난다
            except RedisError as issue:
                log.warning("Redis에 연결할 수 없습니다. 2초 뒤 다시 합니다: %s", issue)
                time.sleep(2)
    finally:
        watcher.stop()


if __name__ == "__main__":
    from app.worker import main as entry  # 큐가 부르는 app.worker와 같은 모듈을 쓴다(_deadline 공유)

    sys.exit(entry())
