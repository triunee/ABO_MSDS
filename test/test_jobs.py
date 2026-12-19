"""작업 기록(app/jobs.py)과 한 트랜잭션 저장 — 중복 저장 · 중단 · 늦게 돌아온 처리. GPU와 Redis 없이 돈다.
Redis와 워커 프로세스를 함께 쓰는 시험은 test/test_worker.py."""
import hashlib
import io
import json
import logging
import os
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
from redis.exceptions import RedisError

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app import job_queue, jobs, main, pipeline_run, worker  # noqa: E402
from app.backends.fake import FakeBackend  # noqa: E402
from app.db import SCHEMA_SQL, Error, Unavailable, connect, hash_file, save_extraction, transaction  # noqa: E402
from dbcase import SERVER, empty_postgres, use_test_db  # noqa: E402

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
        use_test_db(self, main.DB_PATH)
        self.conn = main.db()
        self.addCleanup(self.conn.close)
        self.pdf = self.dir / "a.pdf"
        self.pdf.write_bytes(PDF)
        logging.getLogger("msds").setLevel(logging.CRITICAL)

    def submit(self, data=PDF):
        sha = hashlib.sha256(data).hexdigest()
        main.store_upload(data, sha, "a.pdf")
        return jobs.submit(self.conn, "a.pdf", sha, "qlora")[0]

    def start(self, data=PDF):
        job = self.submit(data)
        return job, jobs.claim(self.conn, job["id"])

    def expire(self, job):
        self.conn.execute("UPDATE extraction_jobs SET lease_until = ? WHERE id = ?", (jobs._time(-1), job["id"]))

    def process(self, job, attempt, backend=None):
        worker.process_job(job, attempt, backend or FakeBackend(0))
        return self.job(job)

    def job(self, job):
        return jobs.get(self.conn, job["id"])

    def counts(self):
        return [self.conn.execute(f"SELECT COUNT(*) AS n FROM {t}").fetchone()["n"] for t in TABLES]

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
        saved = self.process(*self.start())
        self.assertEqual((saved["status"], saved["error_code"]), ("succeeded", None))
        self.assertEqual(main.read_meta(saved["document_id"])["job_id"], saved["id"])
        self.assertTrue(all(self.counts()))

    def test_same_rows_as_pipeline_run(self):
        """워커가 저장한 값이 일괄 처리(app/pipeline_run.py)와 같은지 — 번호 · 시각 · 파일 해시만 다르다."""
        pdf = self.dir / f"{VAL}.pdf"
        pdf.write_bytes(PDF)
        with mock.patch.object(pipeline_run, "get_text", lambda *_: (TEXT, None)):
            other, _, reason = pipeline_run.run_pdf(pdf, "qlora", VAL, self.dir / "other.sqlite", self.dir / "out", saved=True)
        self.assertIsNone(reason)
        sha = main.hash_file(pdf)
        main.store_upload(PDF, sha, pdf.name)
        job, _ = jobs.submit(self.conn, pdf.name, sha, "qlora")
        mine = self.process(job, jobs.claim(self.conn, job["id"]))["document_id"]

        def rows(conn, document_id):
            found = {}
            for table in TABLES:
                key = "id" if table == "msds_documents" else "document_id"
                found[table] = [{k: v for k, v in dict(r).items() if k not in ("id", "document_id", "extracted_at", "rule_json")}
                                for r in conn.execute(f"SELECT * FROM {table} WHERE {key} = ? ORDER BY id", (document_id,))]
            found["rule"] = json.loads(conn.execute("SELECT rule_json FROM msds_documents WHERE id = ?", (document_id,)).fetchone()["rule_json"])
            return found
        conn = connect(self.dir / "other.sqlite")
        self.addCleanup(conn.close)
        self.assertEqual(rows(self.conn, mine), rows(conn, other))

    def test_late_attempt_cannot_save(self):
        job, first = self.start()
        self.expire(job)
        jobs.recover_expired(self.conn)
        second = jobs.claim(self.conn, job["id"])
        self.assertEqual(self.process(job, first)["status"], "running")  # 두 번째 시도는 그대로 진행한다
        self.assertEqual((self.counts(), self.metas()), ([0, 0, 0, 0], []))
        self.assertEqual(self.process(job, second)["status"], "succeeded")
        self.assertEqual(self.process(job, first)["status"], "succeeded")  # 끝난 뒤에 돌아와도 저장하지 않는다
        self.assertEqual((self.counts()[0], len(self.metas())), (1, 1))

    def test_save_error_rolls_back_then_retries(self):
        job, attempt = self.start()
        with mock.patch.object(main, "write_meta", side_effect=OSError("디스크 가득 참")):
            saved = self.process(job, attempt)
        self.assertEqual((self.counts(), saved["status"], saved["error_code"]), ([0, 0, 0, 0], "queued", jobs.INTERNAL_ERROR))
        saved = self.process(job, jobs.claim(self.conn, job["id"]))
        self.assertEqual((self.counts()[0], saved["status"], saved["error_code"]), (1, "succeeded", None))

    def test_inference_error_fails_after_two_attempts(self):
        job, attempt = self.start()
        self.assertEqual(self.process(job, attempt, FakeBackend(0, "error"))["status"], "queued")
        saved = self.process(job, jobs.claim(self.conn, job["id"]), FakeBackend(0, "error"))
        self.assertEqual((saved["status"], saved["error_code"], saved["attempt"]), ("failed", jobs.INFERENCE_ERROR, 2))

    def test_errors_that_never_change_are_not_retried(self):
        saved = self.process(*self.start(), FakeBackend(0, "invalid"))  # 원본 출력은 저장한다
        self.assertEqual((saved["status"], saved["error_code"], self.counts()[0]), ("failed", jobs.INVALID_OUTPUT, 1))
        self.assertIsNotNone(saved["document_id"])
        with mock.patch.object(main, "get_text", lambda *_: (None, "4항 제목 없음")):
            saved = self.process(*self.start())
        self.assertEqual((saved["status"], saved["error_code"]), ("failed", jobs.TEXT_EXTRACTION_FAILED))
        job, attempt = self.start()
        main.upload_path(job["file_hash"], "a.pdf").write_bytes(b"%PDF-broken")
        saved = self.process(job, attempt)
        self.assertEqual((saved["status"], saved["error_code"]), ("failed", jobs.FILE_INVALID))

    def test_simultaneous_saves_get_different_revisions(self):
        def run(_):
            conn = main.db()
            try:
                return save_extraction(conn, self.pdf, "qlora", "{}", None, None)
            finally:
                conn.close()
        with ThreadPoolExecutor(8) as pool:
            list(pool.map(run, range(24)))
        self.assertEqual([r["revision"] for r in self.conn.execute("SELECT revision FROM msds_documents ORDER BY revision")],
                         list(range(1, 25)))

    def test_store_upload_replaces_broken_file(self):
        sha = hash_file(self.pdf)
        broken = main.UPLOADS / sha[:16] / "a.pdf"
        broken.parent.mkdir(parents=True)
        broken.write_bytes(PDF[:5])  # 쓰다가 멈춘 파일
        self.assertEqual(main.store_upload(PDF, sha, "a.pdf").read_bytes(), PDF)
        self.assertEqual([p.name for p in broken.parent.iterdir()], ["a.pdf"])


class ConnectionTest(Base):
    """연결 · 표 만들기 · 확정값 저장(app/db.py)."""

    def test_tables_are_made_once(self):
        with mock.patch.object(type(self.conn), "create") as made:
            main.db().close()
        made.assert_not_called()  # setUp에서 이미 만들었다

    @unittest.skipIf(SERVER, "SQLite 파일 시험")
    def test_tables_are_made_again_if_the_file_is_gone(self):
        self.conn.close()
        main.DB_PATH.unlink()
        self.conn = main.db()
        self.assertEqual(self.counts(), [0, 0, 0, 0])
        self.assertEqual(jobs.queued_ids(self.conn), [])

    def test_first_connections_at_the_same_time(self):
        for i in range(5):
            barrier = threading.Barrier(8)

            def run(_):
                barrier.wait()
                conn = main.db()
                try:
                    return jobs.queued_ids(conn)
                finally:
                    conn.close()
            target = {"MSDS_DATABASE_URL": empty_postgres(self) if SERVER else ""}
            with mock.patch.dict(os.environ, target), mock.patch.object(main, "DB_PATH", self.dir / f"new{i}.sqlite"), \
                    ThreadPoolExecutor(8) as pool:
                self.assertEqual(list(pool.map(run, range(8))), [[]] * 8)

    def test_making_tables_at_the_same_time(self):
        """프로세스가 여럿이면 open_db의 잠금이 막아 주지 못한다 — DB 쪽 잠금만으로 버텨야 한다."""
        for i in range(5):
            target = empty_postgres(self) if SERVER else self.dir / f"made{i}.sqlite"
            barrier = threading.Barrier(8)

            def run(_):
                conn = connect(target)
                try:
                    barrier.wait()
                    conn.create((SCHEMA_SQL, jobs.JOBS_SQL))
                    return conn.execute("SELECT COUNT(*) AS n FROM extraction_jobs").fetchone()["n"]
                finally:
                    conn.close()
            with ThreadPoolExecutor(8) as pool:
                self.assertEqual(list(pool.map(run, range(8))), [0] * 8)

    def test_single_statement_is_saved_at_once_and_transaction_is_all_or_nothing(self):
        other = main.db()
        self.addCleanup(other.close)
        insert = "INSERT INTO msds_documents (file_name, file_hash, model_name, raw_json, extracted_at) VALUES (?, 'h', ?, '', '')"
        count = lambda: other.execute("SELECT COUNT(*) AS n FROM msds_documents").fetchone()["n"]  # noqa: E731
        self.conn.execute(insert, ("a", "m1"))
        self.assertEqual(count(), 1)
        with self.assertRaises(RuntimeError), transaction(self.conn):
            self.conn.execute(insert, ("b", "m2"))
            raise RuntimeError
        self.assertEqual(count(), 1)
        with transaction(self.conn):  # 실패한 뒤에도 같은 연결을 쓸 수 있다
            self.conn.execute(insert, ("b", "m2"))
            self.assertEqual(count(), 1)
        self.assertEqual(count(), 2)

    def test_confirm_saves_every_field_or_none(self):
        document_id = self.process(*self.start())["document_id"]
        client = TestClient(main.app, raise_server_exceptions=False)
        body = {"document_id": document_id, "confirmed_fields": ["product_name", "signal_word"],
                "reviews": {"product_name": {"confirmed_value": "a"}, "signal_word": {"confirmed_value": "경고"}}}
        saved = lambda: self.conn.execute("SELECT COUNT(*) AS n FROM msds_reviews").fetchone()["n"]  # noqa: E731
        real, calls = main.insert_confirmation, []

        def fail_second(*args, **kwargs):
            calls.append(args)
            if len(calls) == 2:
                raise OSError("디스크 가득 참")
            return real(*args, **kwargs)
        with mock.patch.object(main, "insert_confirmation", fail_second):
            self.assertEqual(client.post("/confirm", json=body).status_code, 500)
        self.assertEqual((len(calls), saved()), (2, 0))
        self.assertEqual(client.post("/confirm", json=body).json()["saved_rows"], 2)
        self.assertEqual(saved(), 2)


class TextAndOutageTest(Base):
    def run_output(self, raw):
        backend = FakeBackend(0)
        backend.predict = lambda *_: {**FakeBackend(0).predict(TEXT, "qlora"), "raw": raw}
        return self.process(*self.start(), backend)

    def test_characters_the_db_cannot_store(self):
        label = json.loads((ROOT / "data" / "labels" / f"{VAL}.json").read_text(encoding="utf-8"))
        label["product_name"]["value"] = "A가B나C"
        escaped = json.dumps(label, ensure_ascii=False).replace("A가B나C", "A\\u0000B\\ud800C")  # 글자가 아니라 표기(\\u0000)
        saved = self.run_output(escaped)
        self.assertEqual((saved["status"], saved["attempt"]), ("succeeded", 1))
        doc = main.get_document(self.conn, saved["document_id"])
        self.assertEqual((doc["raw_json"], doc["product_name"]), (escaped, "A\ufffdB\ufffdC"))  # 원본 표기는 그대로
        shown = TestClient(main.app).get("/documents").json()["documents"][0]
        self.assertEqual(shown["extraction"]["product_name"]["value"], "A\ufffdB\ufffdC")
        saved = self.run_output("깨진 출력\x00")  # NUL 글자 자체
        self.assertEqual((saved["error_code"], main.get_document(self.conn, saved["document_id"])["raw_json"]),
                         (jobs.INVALID_OUTPUT, "깨진 출력\ufffd"))

    def test_missing_sealed_list_stops_the_server(self):
        files = {"file": ("a.pdf", PDF)}
        client = TestClient(main.app, raise_server_exceptions=False)
        empty = self.dir / "empty.csv"
        empty.write_text("sha256\n", encoding="utf-8")
        for manifest in (self.dir / "missing.csv", empty):
            with mock.patch.object(main, "TEST_MANIFEST", manifest):
                with self.assertRaisesRegex(RuntimeError, "봉인 해시"), mock.patch("uvicorn.run") as started:
                    main.main(["serve"])
                started.assert_not_called()
                self.assertEqual(client.post("/extract", files=files).status_code, 500)
        self.assertEqual(jobs.queued_ids(self.conn), [])

    def test_db_outage_answers_503_and_keeps_the_job(self):
        job = self.submit()
        client = TestClient(main.app, raise_server_exceptions=False)
        with mock.patch.object(main, "db", side_effect=Unavailable[-1]("연결 끊김")):
            response = client.get("/documents")
            self.assertEqual((response.status_code, "DB" in response.json()["detail"]), (503, True))
            worker.run(job["id"])  # 예외 없이 끝나고 다음 작업을 받는다
        self.assertEqual((self.job(job)["status"], self.job(job)["attempt"]), ("queued", 0))

    def test_watcher_survives_db_and_redis_errors(self):
        watcher = worker.Watcher("시험")
        watcher.state = "ready"
        calls = []

        def sweep(_):
            calls.append(1)
            watcher.wake.set()  # 기다리지 않고 다음 차례로
            if len(calls) <= len(issues):
                raise issues[len(calls) - 1]
            watcher.stopped = True
        issues = [*(kind("끊김") for kind in (*Error, *Unavailable)), RedisError("끊김")]
        with mock.patch.multiple(job_queue, connect=mock.Mock(), report_worker=mock.Mock()), mock.patch.object(worker, "sweep", sweep):
            watcher.start()
            watcher.join(10)
        self.assertEqual(len(calls), len(issues) + 1)

    def test_connection_is_not_held_while_inferring(self):
        opened, real = [], main.db

        def db():
            opened.append(real())
            return opened[-1]
        backend = FakeBackend(0)
        predict = backend.predict

        def check(*args):
            for conn in opened:
                with self.assertRaises(Error):
                    conn.execute("SELECT 1")
            return predict(*args)
        backend.predict = check
        job = self.submit()
        with mock.patch.object(main, "db", db), mock.patch.object(worker, "get_backend", lambda: backend):
            worker.run(job["id"])
        self.assertEqual(self.job(job)["status"], "succeeded")


class KillTest(Base):
    """처리하는 프로세스를 그 자리에서 죽인다(정리 코드가 돌지 않게 os._exit)."""

    CHILD = """
import os, sys
from pathlib import Path
sys.path.insert(0, {root!r})
from app import jobs, main, worker
from app.backends.fake import FakeBackend
d = Path({dir!r})
main.DB_DIR, main.DB_PATH, main.UPLOADS, main.META = d, d / "msds.sqlite", d / "uploads", d / "meta"
main._pdf_pages = lambda _: None
main.get_text = lambda *_: (text, None)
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
worker.process_job(job, attempt, backend)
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
                job = self.submit(PDF + where.encode())
                self.kill(job, where)
                self.assertEqual((self.counts()[0], self.job(job)["status"]), (before, "running"))
                self.expire(job)
                jobs.recover_expired(self.conn)
                saved = self.process(job, jobs.claim(self.conn, job["id"]))
                self.assertEqual((self.counts()[0], saved["attempt"], saved["status"]), (before + 1, 2, "succeeded"))
                self.assertEqual(main.read_meta(saved["document_id"])["job_id"], job["id"])

    def test_killed_after_commit_is_not_processed_again(self):
        job = self.submit()
        self.kill(job, "after_commit")
        jobs.recover_expired(self.conn)
        self.assertEqual((self.job(job)["status"], jobs.claim(self.conn, job["id"]), self.counts()[0]), ("succeeded", None, 1))


class ExtractApiTest(Base):
    """접수와 조회. 큐에 넣는 것은 바꿔 둔다."""

    def setUp(self):
        super().setUp()
        self.sent = []
        patch = mock.patch.multiple(job_queue, try_send=self.sent.append, worker_state=lambda: "ready")
        patch.start()
        self.addCleanup(patch.stop)
        self.client = TestClient(main.app)

    def post(self, data=PDF, name="a.pdf"):
        return self.client.post("/extract", files={"file": (name, io.BytesIO(data))})

    def run_job(self, job, backend=None):
        return self.process(jobs.get(self.conn, job["id"]), jobs.claim(self.conn, job["id"]), backend)

    def test_submit_then_read_result(self):
        response = self.post()
        job = response.json()["job"]
        self.assertEqual((response.status_code, response.json()["created"], job["status"]), (202, True, "queued"))
        again = self.post()  # 진행 중에 같은 파일을 다시 올리면 같은 작업
        self.assertEqual((again.status_code, again.json()["created"], again.json()["job"]["id"]), (200, False, job["id"]))
        self.assertEqual(self.sent, [job["id"]])
        self.assertIsNone(self.client.get(f"/jobs/{job['id']}").json()["document"])
        self.run_job(job)
        body = self.client.get(f"/jobs/{job['id']}").json()
        self.assertEqual((body["job"]["status"], body["document"]["revision"]), ("succeeded", 1))
        self.assertTrue(body["document"]["extraction"]["ingredients"])
        later = self.post().json()["job"]  # 끝난 뒤에는 새 작업 · 새 revision
        self.run_job(later)
        self.assertEqual(self.client.get(f"/jobs/{later['id']}").json()["document"]["revision"], 2)
        self.assertEqual(self.client.get("/jobs/none").status_code, 404)

    def test_list_shows_active_and_unresolved_failures(self):
        first, second = (self.post(PDF + bytes([n])).json()["job"] for n in (1, 2))
        shown = {job["id"]: job for job in self.client.get("/jobs").json()["jobs"]}
        self.assertEqual((shown[first["id"]]["ahead"], shown[second["id"]]["ahead"]), (0, 1))
        self.run_job(first, FakeBackend(0, "invalid"))
        self.run_job(second)
        shown = self.client.get("/jobs").json()["jobs"]
        self.assertEqual([(job["id"], job["error"]["code"]) for job in shown], [(first["id"], jobs.INVALID_OUTPUT)])
        again = self.post(PDF + bytes([1])).json()["job"]  # 다시 올리면 이전 실패는 보이지 않는다
        self.assertEqual([job["id"] for job in self.client.get("/jobs").json()["jobs"]], [again["id"]])

    def test_rejected_before_submit(self):
        self.assertEqual(self.post(b"not a pdf").status_code, 422)
        with mock.patch.object(main, "get_text", lambda *_: (None, "4항 제목 없음")):
            self.assertEqual(self.post().status_code, 422)
        self.assertEqual((self.sent, self.client.get("/jobs").json()["jobs"]), ([], []))

    def test_unusable_file_name(self):
        self.assertEqual(self.post(name="..").json()["job"]["file_name"], "upload.pdf")


if __name__ == "__main__":
    unittest.main()
