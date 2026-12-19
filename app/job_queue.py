"""추출 작업을 워커에게 전달하는 Redis 큐(RQ). 작업 기록의 원본은 DB(app/jobs.py)다.

Redis에는 작업 번호만 넣는다. Redis가 꺼졌거나 데이터가 사라져도 작업은 DB에 남아 있고, 워커의 감시
스레드(app/worker.py)가 큐에 없는 대기 작업을 다시 넣는다. 같은 번호가 두 번 전달돼도 jobs.claim이 한 번만 잡는다.
"""
from __future__ import annotations

import hashlib
import logging
import uuid
from typing import Optional

from redis import Redis
from redis.exceptions import RedisError
from rq import Queue
from rq.serializers import JSONSerializer

from app.settings import data_dir, database_url, redis_url

log = logging.getLogger("msds.queue")
WORKER_TTL = 45  # 워커가 이 시간(초) 동안 신호를 보내지 않으면 꺼진 것으로 본다
WORKER_ENTRY = "app.worker.run"


def _scope() -> str:
    """저장 폴더와 DB마다 큐를 나눈다 — 실제 DB의 작업을 시험용 DB를 보는 워커가 가져가지 않게.
    API와 워커는 같은 MSDS_DATA_DIR과 MSDS_DATABASE_URL을 써야 한다."""
    return hashlib.sha256(f"{data_dir()}{database_url() or ''}".encode()).hexdigest()[:8]


def connect(timeout: Optional[float] = 1) -> Redis:
    """timeout은 API처럼 오래 기다리면 안 되는 쪽에서 쓴다. 워커는 큐를 기다려야 해서 None."""
    return Redis.from_url(redis_url(), socket_connect_timeout=timeout, socket_timeout=timeout)


def queue(connection: Redis) -> Queue:
    return Queue(f"extract-{_scope()}", connection=connection, serializer=JSONSerializer)


def send(connection: Redis, job_id: str) -> None:
    """작업 번호를 큐에 넣는다. 재시도는 RQ가 아니라 작업 기록으로 관리한다."""
    queue(connection).enqueue(WORKER_ENTRY, job_id, job_id=f"{job_id}-{uuid.uuid4().hex[:8]}", result_ttl=0, failure_ttl=24 * 3600)


def try_send(job_id: str) -> bool:
    """Redis가 꺼져 있어도 접수는 성공이다(작업은 DB에 있다). 켜지면 워커가 다시 넣는다."""
    connection = connect()
    try:
        send(connection, job_id)
        return True
    except RedisError as issue:
        log.warning("작업 %s를 큐에 넣지 못했습니다. 워커가 나중에 다시 넣습니다: %s", job_id, issue)
        return False
    finally:
        connection.close()


def waiting_ids(connection: Redis) -> set[str]:
    """큐에 들어 있는 작업 번호(뒤에 붙인 구분자는 뗀다)."""
    return {rq_id.rsplit("-", 1)[0] for rq_id in queue(connection).get_job_ids()}


def report_worker(connection: Redis, name: str, state: str) -> None:
    """워커가 살아 있다는 신호. state: loading(모델 올리는 중) | ready"""
    connection.set(f"msds:worker:{_scope()}:{name}", state, ex=WORKER_TTL)


def forget_worker(connection: Redis, name: str) -> None:
    connection.delete(f"msds:worker:{_scope()}:{name}")


def worker_state() -> str:
    """ready | loading | off | unknown(Redis에 연결할 수 없음)"""
    connection = connect()
    try:
        keys = list(connection.scan_iter(f"msds:worker:{_scope()}:*"))
        states = {value for value in connection.mget(keys) if value} if keys else set()
    except RedisError:
        return "unknown"
    finally:
        connection.close()
    return "ready" if b"ready" in states else "loading" if states else "off"
