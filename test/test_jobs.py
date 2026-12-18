"""작업 기록(app/jobs.py)과 한 트랜잭션 저장 — 중복 저장 · 중단 · 늦게 돌아온 처리. GPU 없이 돈다."""
import io
import json
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest import mock

from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app import jobs, main  # noqa: E402
from app.backends.fake import FakeBackend  # noqa: E402
from app.db import hash_file, save_extraction  # noqa: E402

VAL = "KR-ITW-001"
TEXT = (ROOT / "data" / "text" / f"{VAL}.txt").read_text(encoding="utf-8")
PDF = b"%PDF-1.4 test"
TABLES = ("msds_documents", "msds_ingredients", "msds_classifications", "msds_hazard_statements")


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        patch = mock.patch.multiple(main, DB_DIR=self.dir, DB_PATH=self.dir / "msds.sqlite", UPLOADS=self.dir / "uploads",
                                    META=self.dir / "meta", _pdf_pages=lambda _: None, get_text=lambda *_: (TEXT, None))
        patch.start()
        self.addCleanup(patch.stop)
        self.conn = main.db()
        self.addCleanup(self.conn.close)
        self.pdf = self.dir / "a.pdf"
        self.pdf.write_bytes(PDF)

    def start(self, name="a.pdf", sha="h1"):
        job, _ = jobs.submit(self.conn, name, sha, "qlora")
        return job, jobs.claim(self.conn, job["id"])

    def expire(self, job):
        with self.conn:
            self.conn.execute("UPDATE extraction_jobs SET lease_until = ? WHERE id = ?", (jobs._time(-1), job["id"]))

    def process(self, job, attempt, backend=None):
        return main.process_job(self.conn, job, attempt, self.pdf, TEXT, backend or FakeBackend(0))

    def job(self, job):
        return jobs.get(self.conn, job["id"])

    def counts(self):
        return [self.conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in TABLES]

    def metas(self):
        return sorted(p.name for p in (self.dir / "meta").glob("*")) if (self.dir / "meta").exists() else []


class JobRecordTest(Base):
    def test_one_active_job_per_file_and_model(self):
        first, created = jobs.submit(self.conn, "a.pdf", "h1", "qlora")
        again, created_again = jobs.submit(self.conn, "b.pdf", "h1", "qlora")
        self.assertEqual((created, created_again, again["id"]), (True, False, first["id"]))
        self.assertTrue(jobs.submit(self.conn, "a.pdf", "h1", "base")[1])  # 모델이 다르면 다른 작업
        jobs.fail(self.conn, first["id"], jobs.claim(self.conn, first["id"]), "X", "끝남")
        self.assertTrue(jobs.submit(self.conn, "a.pdf", "h1", "qlora")[1])  # 끝난 뒤에는 새 작업

    def test_simultaneous_submit_and_claim(self):
        for i in range(10):
            barrier = threading.Barrier(8)

            def run(_):
                conn = main.db()
                try:
                    barrier.wait()
                    job, created = jobs.submit(conn, "a.pdf", f"same-{i}", "qlora")
                    return job["id"], created, jobs.claim(conn, job["id"])
                finally:
                    conn.close()
            with ThreadPoolExecutor(8) as pool:
                got = list(pool.map(run, range(8)))
            self.assertEqual(len({g[0] for g in got}), 1)
            self.assertEqual(sum(g[1] for g in got), 1)
            self.assertEqual([g[2] for g in got if g[2] is not None], [1])  # 한 쪽만 잡는다

    def test_expired_job_returns_to_queue_then_fails(self):
        job, attempt = self.start()
        jobs.recover_expired(self.conn)
        self.assertEqual(self.job(job)["status"], "running")  # 기한 전에는 건드리지 않는다
        self.expire(job)
        jobs.recover_expired(self.conn)
        self.assertEqual((self.job(job)["status"], attempt), ("queued", 1))
        self.assertEqual(jobs.claim(self.conn, job["id"]), 2)
        self.expire(job)
        jobs.recover_expired(self.conn)
        self.assertEqual((self.job(job)["status"], self.job(job)["error_code"]), ("failed", jobs.WORKER_LOST))

    def test_keep_alive_extends_lease(self):
        job, attempt = self.start()
        self.expire(job)
        with mock.patch.object(jobs, "HEARTBEAT_SECONDS", 0.02), jobs.keep_alive(main.db, job["id"], attempt):
            deadline = time.monotonic() + 5
            while self.job(job)["lease_until"] < jobs._time() and time.monotonic() < deadline:
                time.sleep(0.01)
        self.assertGreater(self.job(job)["lease_until"], jobs._time(30))
        self.assertFalse(jobs.renew(self.conn, job["id"], attempt + 1))


class SaveTest(Base):
    def test_success_links_document(self):
        job, attempt = self.start()
        document_id, shown = self.process(job, attempt)
        saved = self.job(job)
        self.assertTrue(shown)
        self.assertEqual((saved["status"], saved["document_id"], saved["error_code"]), ("succeeded", document_id, None))
        self.assertEqual(main.read_meta(document_id)["job_id"], job["id"])
        self.assertTrue(all(self.counts()))

    def test_late_attempt_cannot_save(self):
        job, first = self.start()
        self.expire(job)
        jobs.recover_expired(self.conn)
        second = jobs.claim(self.conn, job["id"])
        with self.assertRaises(jobs.JobLost):
            self.process(job, first)
        self.assertEqual((self.counts(), self.metas()), ([0, 0, 0, 0], []))
        self.assertEqual(self.job(job)["status"], "running")  # 두 번째 시도는 그대로 진행한다
        self.process(job, second)
        with self.assertRaises(jobs.JobLost):  # 끝난 뒤에 돌아와도 저장하지 않는다
            self.process(job, first)
        self.assertEqual((self.counts()[0], len(self.metas())), (1, 1))

    def test_save_error_rolls_everything_back(self):
        job, attempt = self.start()
        with mock.patch.object(main, "write_meta", side_effect=OSError("디스크 가득 참")), self.assertRaises(OSError):
            self.process(job, attempt)
        self.assertEqual(self.counts(), [0, 0, 0, 0])
        self.assertEqual((self.job(job)["status"], self.job(job)["error_code"]), ("failed", jobs.INTERNAL_ERROR))

    def test_invalid_output_keeps_raw(self):
        job, attempt = self.start()
        document_id, shown = self.process(job, attempt, FakeBackend(0, "invalid"))
        saved = self.job(job)
        self.assertFalse(shown)
        self.assertEqual((saved["status"], saved["error_code"], saved["document_id"]), ("failed", jobs.INVALID_OUTPUT, document_id))

    def test_simultaneous_saves_get_different_revisions(self):
        def run(_):
            conn = main.db()
            try:
                return save_extraction(conn, self.pdf, "qlora", "{}", None, None)
            finally:
                conn.close()
        with ThreadPoolExecutor(8) as pool:
            list(pool.map(run, range(24)))
        self.assertEqual([r[0] for r in self.conn.execute("SELECT revision FROM msds_documents ORDER BY revision")],
                         list(range(1, 25)))

    def test_store_upload_replaces_broken_file(self):
        sha = hash_file(self.pdf)
        broken = main.UPLOADS / sha[:16] / "a.pdf"
        broken.parent.mkdir(parents=True)
        broken.write_bytes(PDF[:5])  # 쓰다가 멈춘 파일
        self.assertEqual(main.store_upload(PDF, sha, "a.pdf").read_bytes(), PDF)
        self.assertEqual([p.name for p in broken.parent.iterdir()], ["a.pdf"])


class KillTest(Base):
    """처리하는 프로세스를 그 자리에서 죽인다(정리 코드가 돌지 않게 os._exit)."""

    CHILD = """
import os, sys
from pathlib import Path
sys.path.insert(0, {root!r})
from app import jobs, main
from app.backends.fake import FakeBackend
d = Path({dir!r})
main.DB_DIR, main.DB_PATH, main.UPLOADS, main.META = d, d / "msds.sqlite", d / "uploads", d / "meta"
main._pdf_pages = lambda _: None
text = Path({text!r}).read_text(encoding="utf-8")
conn = main.db()
job = jobs.get(conn, {job!r})
attempt = jobs.claim(conn, job["id"])
backend = FakeBackend(0)
where = {where!r}
if where == "inference":
    backend.predict = lambda *_: os._exit(9)
elif where == "before_commit":
    real = main.write_meta
    main.write_meta = lambda *a: (real(*a), os._exit(9))
main.process_job(conn, job, attempt, d / "a.pdf", text, backend)
os._exit(9)  # 저장 직후
"""

    def kill(self, job, where):
        code = self.CHILD.format(root=str(ROOT), dir=str(self.dir), text=str(ROOT / "data/text" / f"{VAL}.txt"),
                                 job=job["id"], where=where)
        self.assertEqual(subprocess.run([sys.executable, "-c", code], timeout=60).returncode, 9)

    def test_killed_before_commit_is_processed_again_once(self):
        for where in ("inference", "before_commit"):
            with self.subTest(where):
                before = self.counts()[0]
                job, _ = jobs.submit(self.conn, "a.pdf", where, "qlora")
                self.kill(job, where)
                self.assertEqual((self.counts()[0], self.job(job)["status"]), (before, "running"))
                self.expire(job)
                again, created = jobs.submit(self.conn, "a.pdf", where, "qlora")  # 같은 파일을 다시 올리면 이어서 처리한다
                self.assertEqual((again["id"], created), (job["id"], False))
                document_id, _ = self.process(job, jobs.claim(self.conn, job["id"]))
                self.assertEqual((self.counts()[0], self.job(job)["attempt"]), (before + 1, 2))
                self.assertEqual(main.read_meta(document_id)["job_id"], job["id"])

    def test_killed_after_commit_is_not_processed_again(self):
        job, _ = jobs.submit(self.conn, "a.pdf", "h1", "qlora")
        self.kill(job, "after_commit")
        jobs.recover_expired(self.conn)
        self.assertEqual((self.job(job)["status"], jobs.claim(self.conn, job["id"]), self.counts()[0]), ("succeeded", None, 1))


class ExtractApiTest(Base):
    def post(self, data=PDF, name="a.pdf"):
        return TestClient(main.app).post("/extract", files={"file": (name, io.BytesIO(data))})

    def test_same_file_while_running_is_refused_and_later_makes_new_revision(self):
        entered, release = threading.Event(), threading.Event()

        class Slow(FakeBackend):
            def predict(self, text, model_name):
                entered.set()
                release.wait(20)
                return super().predict(text, model_name)

        with mock.patch.object(main, "get_backend", lambda: Slow(0)), ThreadPoolExecutor(1) as pool:
            first = pool.submit(self.post)
            self.assertTrue(entered.wait(20))
            try:
                self.assertEqual(self.post().status_code, 409)
            finally:
                release.set()
            self.assertEqual(first.result().status_code, 200)
            self.assertEqual(self.post().json()["document"]["revision"], 2)

    def test_unusable_file_name(self):
        with mock.patch.object(main, "get_backend", lambda: FakeBackend(0)):
            response = self.post(name="..")
        self.assertEqual((response.status_code, response.json()["document"]["file_name"]), (200, "upload.pdf"))


if __name__ == "__main__":
    unittest.main()
