"""워커(app/worker.py)와 큐(app/job_queue.py)를 실제 Redis · 별도 프로세스로 시험한다. 모델은 가짜다.

  docker run -d --rm --name msds-redis-test -p 127.0.0.1:6390:6379 redis:8.2.13-alpine
  MSDS_TEST_REDIS_URL=redis://127.0.0.1:6390/0 python3 test/test_worker.py

MSDS_TEST_REDIS_URL이 없으면 건너뛴다(CI는 항상 준다). 큐 이름이 저장 폴더마다 달라 다른 큐는 건드리지 않는다.
"""
import io
import os
import signal
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import httpx  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app import job_queue, jobs, main  # noqa: E402
from dbcase import use_test_db  # noqa: E402

REDIS = os.getenv("MSDS_TEST_REDIS_URL")
DEAD_REDIS = "redis://127.0.0.1:1/0"
TEXT = ROOT / "data" / "text" / "KR-ITW-001.txt"
# PDF 해석만 준비한 텍스트로 바꾸고 나머지는 실제 워커 그대로 돌린다
CHILD = f"""
import sys
from pathlib import Path
sys.path.insert(0, {str(ROOT)!r})
from app import main, worker
from app.backends.fake import FakeBackend
text = Path({str(TEXT)!r}).read_text(encoding="utf-8")
main.get_text, main._pdf_pages = (lambda *_: (text, None)), (lambda _: None)
"""
STUCK = """
import time
from rq.timeouts import JobTimeoutException
def stuck(self, text, model_name):  # 시간 초과 신호를 받아도 끝나지 않는 추론
    while True:
        try:
            time.sleep(60)
        except JobTimeoutException:
            pass
FakeBackend.predict = stuck
worker.HARD_LIMIT_MARGIN = 1
"""
DIES_AFTER_SAVE = """
import os
save = worker.process_job
worker.process_job = lambda *a: (save(*a), os._exit(9))
"""
LOAD_FAILS = """
def load(self):
    raise RuntimeError("어댑터 없음")
FakeBackend.load = load
"""


@unittest.skipUnless(REDIS, "MSDS_TEST_REDIS_URL 없음")
class WorkerTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name).resolve()
        self.env = {"MSDS_REDIS_URL": REDIS, "MSDS_DATA_DIR": str(self.dir), "MSDS_BACKEND": "fake", "MSDS_LEASE_SECONDS": "2",
                    "MSDS_FAKE_SECONDS": "0", "MSDS_FAKE_MODE": "ok", "MSDS_JOB_TIMEOUT": "60"}  # 시험마다 워커 쪽 값만 바꾼다
        for patch in (mock.patch.dict(os.environ, self.env),
                      mock.patch.multiple(main, DB_DIR=self.dir, DB_PATH=self.dir / "msds.sqlite", UPLOADS=self.dir / "uploads",
                                          META=self.dir / "meta", _pdf_pages=lambda _: None,
                                          get_text=lambda *_: (TEXT.read_text(encoding="utf-8"), None))):
            patch.start()
            self.addCleanup(patch.stop)
        use_test_db(self, main.DB_PATH)
        self.redis = job_queue.connect()
        self.addCleanup(self.redis.close)
        self.addCleanup(lambda: job_queue.queue(self.redis).delete(delete_jobs=True))
        self.client = TestClient(main.app)
        self.conn = main.db()
        self.addCleanup(self.conn.close)

    def worker(self, extra="", **env):
        return self.spawn(extra + "\nsys.exit(worker.main())", env)

    def api(self):
        """서버를 별도 프로세스로 켠다 → (프로세스, 주소)"""
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        proc = self.spawn(f"\nimport uvicorn\nuvicorn.run(main.app, host='127.0.0.1', port={port}, log_level='warning')", {})
        url = f"http://127.0.0.1:{port}"

        def up():
            try:
                return httpx.get(url + "/documents").status_code == 200
            except httpx.TransportError:
                return False
        self.wait(up)
        return proc, url

    def spawn(self, code, env):
        log = open(self.dir / "worker.log", "ab")
        self.addCleanup(log.close)
        proc = subprocess.Popen([sys.executable, "-c", CHILD + code], stdout=log, stderr=log, env={**os.environ, **env})
        self.addCleanup(proc.wait)
        self.addCleanup(proc.kill)
        return proc

    def post(self, n=0):
        response = self.client.post("/extract", files={"file": (f"{n}.pdf", io.BytesIO(b"%PDF-" + str(n).encode()))})
        self.assertIn(response.status_code, (200, 202), response.text)
        return response.json()

    def wait(self, check, seconds=30):
        deadline = time.monotonic() + seconds
        while not check():
            if time.monotonic() > deadline:
                self.fail("시간 안에 끝나지 않음\n" + (self.dir / "worker.log").read_text(encoding="utf-8")[-3000:])
            time.sleep(0.05)

    def job(self, job_id):
        return jobs.get(self.conn, job_id)

    def wait_status(self, job_id, *status):
        self.wait(lambda: self.job(job_id)["status"] in status)
        return self.job(job_id)

    def documents(self):
        return self.conn.execute("SELECT COUNT(*) AS n FROM msds_documents").fetchone()["n"]

    def test_jobs_wait_for_worker_and_run_in_order(self):
        first = self.post(0)
        ids = [first["job"]["id"], self.post(1)["job"]["id"], self.post(2)["job"]["id"]]
        self.assertEqual((first["worker"], [self.job(i)["status"] for i in ids]), ("off", ["queued"] * 3))
        for _ in range(2):  # 같은 작업이 여러 번 전달돼도 한 번만 처리한다
            job_queue.send(self.redis, ids[0])
        proc = self.worker()
        done = [self.wait_status(i, "succeeded") for i in ids]
        self.assertEqual([j["started_at"] for j in done], sorted(j["started_at"] for j in done))
        self.wait(lambda: not job_queue.waiting_ids(self.redis))
        self.assertEqual((self.documents(), [j["attempt"] for j in done]), (3, [1, 1, 1]))
        self.wait(lambda: job_queue.worker_state() == "ready", 1)
        self.assertTrue(self.client.get(f"/jobs/{ids[0]}").json()["document"]["extraction"])
        proc.send_signal(signal.SIGTERM)
        self.assertEqual(proc.wait(20), 0)
        self.assertEqual(job_queue.worker_state(), "off")

    def test_killed_worker_is_replaced(self):
        job_id = self.post()["job"]["id"]
        first = self.worker(MSDS_FAKE_SECONDS="60")
        self.wait_status(job_id, "running")
        first.kill()
        first.wait()
        self.assertEqual((self.job(job_id)["status"], self.documents()), ("running", 0))
        self.worker()
        done = self.wait_status(job_id, "succeeded", "failed")
        self.assertEqual((done["status"], done["attempt"], self.documents()), ("succeeded", 2, 1))

    def test_killed_right_after_save_is_not_repeated(self):
        job_id = self.post()["job"]["id"]
        self.assertEqual(self.worker(DIES_AFTER_SAVE).wait(30), 9)
        self.worker()
        following = self.post(1)["job"]["id"]  # 다시 켠 워커가 다음 작업까지 처리한 뒤에 본다
        self.wait_status(following, "succeeded")
        self.assertEqual((self.job(job_id)["status"], self.job(job_id)["attempt"], self.documents()), ("succeeded", 1, 2))

    def test_api_killed_while_processing(self):
        api, url = self.api()

        def upload(n):
            files = {"file": (f"{n}.pdf", b"%PDF-" + str(n).encode())}
            return httpx.post(url + "/extract", files=files, timeout=30).json()["job"]["id"]
        with ThreadPoolExecutor(6) as pool:  # 서로 다른 5건 + 같은 파일 한 번 더
            ids = list(pool.map(upload, [0, 1, 2, 3, 4, 0]))
        self.assertEqual((len(set(ids)), ids[0]), (5, ids[5]))
        self.worker(MSDS_FAKE_SECONDS="1")
        self.wait(lambda: any(self.job(i)["status"] == "running" for i in ids))
        self.assertEqual(httpx.get(url + "/documents").status_code, 200)  # 추론 중에도 조회가 된다
        api.kill()
        api.wait()
        _, url = self.api()
        shown = {job["id"] for job in httpx.get(url + "/jobs").json()["jobs"]}
        self.assertTrue(shown and shown <= set(ids))  # 다시 켠 서버가 남은 작업을 이어서 보여 준다
        for job_id in ids:
            self.assertEqual(self.wait_status(job_id, "succeeded", "failed")["attempt"], 1)
        self.assertEqual((self.documents(), len(httpx.get(url + "/documents").json()["documents"])), (5, 5))

    def test_stop_signal_finishes_current_job(self):
        job_id, waiting = self.post(0)["job"]["id"], self.post(1)["job"]["id"]
        proc = self.worker(MSDS_FAKE_SECONDS="1.5")
        self.wait_status(job_id, "running")
        proc.send_signal(signal.SIGTERM)
        self.assertEqual(proc.wait(20), 0)
        self.assertEqual([self.job(i)["status"] for i in (job_id, waiting)], ["succeeded", "queued"])

    def test_redis_down_at_submit(self):
        with mock.patch.dict(os.environ, {"MSDS_REDIS_URL": DEAD_REDIS}), self.assertLogs("msds.queue", "WARNING"):
            body = self.post()
        self.assertEqual((body["job"]["status"], body["worker"]), ("queued", "unknown"))
        self.worker()  # 큐에는 없지만 DB에 남은 작업을 찾아 처리한다
        self.wait_status(body["job"]["id"], "succeeded")

    def test_queue_lost_while_waiting(self):
        self.worker(MSDS_FAKE_SECONDS="1")
        ids = [self.post(n)["job"]["id"] for n in range(3)]
        self.wait_status(ids[0], "running")
        job_queue.queue(self.redis).empty()  # Redis 데이터가 사라진 상황
        for job_id in ids:
            self.wait_status(job_id, "succeeded")
        self.assertEqual(self.documents(), 3)

    def test_timeout_then_next_job_runs(self):
        job_id = self.post()["job"]["id"]
        self.worker(MSDS_FAKE_SECONDS="30", MSDS_JOB_TIMEOUT="1")
        failed = self.wait_status(job_id, "failed", "succeeded")
        self.assertEqual((failed["error_code"], failed["attempt"], self.documents()), (jobs.TIMEOUT, 2, 0))
        following = self.post(1)["job"]["id"]  # 워커는 살아 있고 다음 작업을 잡는다
        self.wait_status(following, "running")

    def test_stuck_worker_exits(self):
        job_id = self.post()["job"]["id"]
        self.assertEqual(self.worker(STUCK, MSDS_JOB_TIMEOUT="1").wait(30), 1)
        self.worker()
        self.assertEqual(self.wait_status(job_id, "succeeded", "failed")["status"], "succeeded")
        self.assertEqual(self.documents(), 1)

    def test_model_load_failure_keeps_jobs(self):
        job_id = self.post()["job"]["id"]
        self.assertEqual(self.worker(LOAD_FAILS).wait(30), 1)
        self.assertEqual((self.job(job_id)["status"], self.job(job_id)["attempt"]), ("queued", 0))

    def test_worker_waits_for_redis(self):
        proc = self.worker(MSDS_REDIS_URL=DEAD_REDIS)
        self.wait(lambda: "2초 뒤 다시 합니다" in (self.dir / "worker.log").read_text(encoding="utf-8"))
        self.assertIsNone(proc.poll())


if __name__ == "__main__":
    unittest.main()
