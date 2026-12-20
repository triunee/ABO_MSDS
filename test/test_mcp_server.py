"""MCP 서버(app/mcp_server.py) 시험. 모델은 가짜다.

- McpToolTest: Redis 없이 돈다. 허용 폴더 · 봉인 해시 · 입력 검사 · API 꺼짐을 API에 보내기 전에 막는지 본다.
- McpEndToEndTest: MCP 클라이언트 ─stdio─▶ MCP 서버 ─HTTP─▶ API(uvicorn) ─Redis─▶ 워커(가짜 모델) ─▶ DB를
  모두 별도 프로세스로 켜고 추출 → 대기 → 조회 → 확정까지 도구로 부른다. MSDS_TEST_REDIS_URL이 없으면 건너뛴다(CI는 항상 준다).

  docker run -d --rm --name msds-redis-test -p 127.0.0.1:6390:6379 redis:8.2.13-alpine
  MSDS_TEST_REDIS_URL=redis://127.0.0.1:6390/0 python3 test/test_mcp_server.py
"""
import hashlib
import json
import os
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import anyio  # noqa: E402
import httpx  # noqa: E402
from mcp import Client  # noqa: E402
from mcp.client.stdio import StdioServerParameters  # noqa: E402

from app import mcp_server  # noqa: E402
from dbcase import use_test_db  # noqa: E402  (MSDS_TEST_DATABASE_URL이 있으면 PostgreSQL — CI가 한 번 더 돌린다)

REDIS = os.getenv("MSDS_TEST_REDIS_URL")
DEAD_API = "http://127.0.0.1:1"
TEXT = ROOT / "data" / "text" / "KR-ITW-001.txt"  # val 문서 — 가짜 모델이 저장된 r1 출력을 돌려준다
# PDF 해석만 준비한 텍스트로 바꾸고 나머지(API · 워커)는 실제 코드 그대로 돌린다(test/test_worker.py와 같은 방식)
CHILD = f"""
import sys
from pathlib import Path
sys.path.insert(0, {str(ROOT)!r})
from app import main, worker
text = Path({str(TEXT)!r}).read_text(encoding="utf-8")
main.get_text, main._pdf_pages = (lambda *_: (text, None)), (lambda _: None)
"""


def call(server, tool, args=None, **client_options):
    """도구 1회 호출 → (오류 여부, 결과 dict 또는 오류 문장)"""
    async def run():
        async with Client(server, **client_options) as client:
            return await client.call_tool(tool, args or {})
    result = anyio.run(run)
    text = result.content[0].text if result.content else ""
    return result.is_error, (text if result.is_error else json.loads(text))


class McpToolTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name).resolve()
        self.roots = self.dir / "allowed"
        self.roots.mkdir()
        patch = mock.patch.dict(os.environ, {"MSDS_API_URL": DEAD_API, "MSDS_MCP_ROOTS": str(self.roots)})
        patch.start()
        self.addCleanup(patch.stop)

    def pdf(self, name="a.pdf", data=b"%PDF-1.4 test", folder=None):
        path = (folder or self.roots) / name
        path.write_bytes(data)
        return path

    def error(self, tool, args):
        is_error, text = call(mcp_server.mcp, tool, args)
        self.assertTrue(is_error, text)
        return text

    def test_tools_and_annotations(self):
        async def run():
            async with Client(mcp_server.mcp) as client:
                return (await client.list_tools()).tools
        tools = {t.name: t for t in anyio.run(run)}
        self.assertEqual(set(tools), {"extract_pdf", "get_job", "list_jobs", "list_documents", "get_document", "confirm_fields"})
        self.assertEqual({n for n, t in tools.items() if t.annotations.read_only_hint},
                         {"get_job", "list_jobs", "list_documents", "get_document"})

    def test_extract_refuses_before_sending(self):
        outside = self.pdf(folder=self.dir)
        self.assertIn("허용된 폴더 밖", self.error("extract_pdf", {"path": str(outside)}))
        link = self.roots / "link.pdf"  # 허용 폴더 안의 링크라도 실제 위치가 밖이면 막는다
        link.symlink_to(outside)
        self.assertIn("허용된 폴더 밖", self.error("extract_pdf", {"path": str(link)}))
        self.assertIn("절대 경로", self.error("extract_pdf", {"path": "a.pdf"}))
        self.assertIn("PDF 형식이 아닙니다", self.error("extract_pdf", {"path": str(self.pdf(data=b"not a pdf"))}))
        self.assertIn("PDF 파일이 아니거나", self.error("extract_pdf", {"path": str(self.pdf("a.txt"))}))
        self.assertTrue(self.error("extract_pdf", {"path": str(self.pdf()), "model": "gpt"}))

    def test_sealed_document_is_not_sent(self):
        sealed = self.pdf("sealed.pdf", b"%PDF-sealed")
        manifest = self.dir / "manifest.csv"
        manifest.write_text("sha256\n" + hashlib.sha256(b"%PDF-sealed").hexdigest() + "\n", encoding="utf-8")
        with mock.patch.object(mcp_server, "TEST_MANIFEST", manifest), \
                mock.patch.object(mcp_server, "call_api", side_effect=AssertionError("API를 부르면 안 됨")):
            self.assertIn("봉인된 test 문서", self.error("extract_pdf", {"path": str(sealed)}))
        with mock.patch.object(mcp_server, "TEST_MANIFEST", self.dir / "none.csv"):  # 목록이 없으면 아무것도 올리지 않는다
            self.assertIn("봉인 해시 목록", self.error("extract_pdf", {"path": str(self.pdf())}))

    def test_api_down_is_reported(self):
        self.assertIn("연결할 수 없습니다", self.error("extract_pdf", {"path": str(self.pdf())}))
        self.assertIn("연결할 수 없습니다", self.error("list_documents", {}))

    def test_bad_arguments(self):
        self.assertIn("UUID", self.error("get_job", {"job_id": "../documents"}))
        self.assertIn("wait_seconds", self.error("get_job", {"job_id": "0" * 8 + "-0000-0000-0000-" + "0" * 12, "wait_seconds": 61}))
        self.assertIn("limit", self.error("list_documents", {"limit": 0}))
        self.assertIn("알 수 없는 필드", self.error("confirm_fields", {"document_id": 1, "fields": {"supplier": {}}}))
        self.assertIn("list_status", self.error("confirm_fields", {"document_id": 1, "fields": {"ingredients": []},
                                                                   "list_status": {"ingredients": "없음"}}))


@unittest.skipUnless(REDIS, "MSDS_TEST_REDIS_URL 없음")
class McpEndToEndTest(unittest.TestCase):
    def setUp(self):
        from app import job_queue, main

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name).resolve()
        self.roots = self.dir / "pdfs"
        self.roots.mkdir()
        env = {"MSDS_REDIS_URL": REDIS, "MSDS_DATA_DIR": str(self.dir / "db"), "MSDS_BACKEND": "fake",
               "MSDS_FAKE_SECONDS": "0.5", "MSDS_FAKE_MODE": "ok"}
        for patch in (mock.patch.dict(os.environ, env),
                      mock.patch.multiple(main, DB_DIR=self.dir / "db", DB_PATH=self.dir / "db" / "msds.sqlite")):
            patch.start()
            self.addCleanup(patch.stop)
        use_test_db(self, main.DB_PATH)
        redis = job_queue.connect()
        self.addCleanup(redis.close)
        self.addCleanup(lambda: job_queue.queue(redis).delete(delete_jobs=True))
        self.main = main

        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        self.api_url = f"http://127.0.0.1:{port}"
        self.spawn(f"import uvicorn\nuvicorn.run(main.app, host='127.0.0.1', port={port}, log_level='warning')")
        self.spawn("sys.exit(worker.main())")
        self.wait(self.api_up)
        self.server = StdioServerParameters(command=sys.executable, args=["-m", "app.mcp_server"], cwd=str(ROOT),
                                            env={"MSDS_API_URL": self.api_url, "MSDS_MCP_ROOTS": str(self.roots)})

    def spawn(self, code):
        log = open(self.dir / "server.log", "ab")
        self.addCleanup(log.close)
        proc = subprocess.Popen([sys.executable, "-c", CHILD + code], stdout=log, stderr=log, env=dict(os.environ))
        self.addCleanup(proc.wait)
        self.addCleanup(proc.kill)

    def api_up(self):
        try:
            return httpx.get(self.api_url + "/health").status_code == 200
        except httpx.TransportError:
            return False

    def wait(self, check, seconds=30):
        deadline = time.monotonic() + seconds
        while not check():
            if time.monotonic() > deadline:
                self.fail("시간 안에 끝나지 않음\n" + (self.dir / "server.log").read_text(encoding="utf-8")[-3000:])
            time.sleep(0.1)

    def count(self, conn, table):
        return conn.execute(f"SELECT COUNT(*) AS n FROM {table}").fetchone()["n"]

    def test_extract_wait_read_confirm(self):
        pdf = self.roots / "sample.pdf"
        pdf.write_bytes(b"%PDF-mcp-e2e")

        async def run():
            # 한 세션(서버 프로세스 하나)으로 시연 순서대로 부른다
            async with Client(self.server, read_timeout_seconds=90) as client:
                async def tool(name, args=None):
                    result = await client.call_tool(name, args or {})
                    self.assertFalse(result.is_error, result.content[0].text if result.content else result)
                    return json.loads(result.content[0].text)
                out = {"extract": await tool("extract_pdf", {"path": str(pdf)})}
                job_id = out["extract"]["job"]["id"]
                out["again"] = await tool("extract_pdf", {"path": str(pdf)})  # 처리 중 같은 파일은 같은 작업
                out["job"] = await tool("get_job", {"job_id": job_id, "wait_seconds": 30})
                document_id = out["job"]["document"]["document_id"]
                out["jobs"] = await tool("list_jobs")
                out["list"] = await tool("list_documents", {"limit": 5})
                out["doc"] = await tool("get_document", {"document_id": document_id})
                product = out["doc"]["fields"]["product_name"]["value"]
                corrected = {**product, "value": product["value"] + " (확정)"}
                out["confirm"] = await tool("confirm_fields", {"document_id": document_id, "fields": {"product_name": corrected}})
                out["after"] = await tool("get_document", {"document_id": document_id, "include_source_text": True})
                bad = await client.call_tool("confirm_fields", {"document_id": document_id,
                                                                "fields": {"signal_word": {"value": "위험"}}})
                out["bad"] = (bad.is_error, bad.content[0].text)
                return out
        out = anyio.run(run)

        self.assertEqual(out["extract"]["job"]["status"], "queued")
        self.assertEqual((out["again"]["created"], out["again"]["job"]["id"]), (False, out["extract"]["job"]["id"]))
        job = out["job"]["job"]
        self.assertEqual((job["status"], job["attempt"], job["error"]), ("succeeded", 1, None))
        self.assertEqual(out["job"]["document"]["document_id"], job["document_id"])
        self.assertIn(out["jobs"]["worker"], ("ready", "loading"))
        self.assertEqual([d["document_id"] for d in out["list"]["documents"]], [job["document_id"]])

        doc = out["doc"]
        self.assertTrue(doc["model"].endswith("(가짜 모델)"))
        self.assertEqual(set(doc["fields"]), set(mcp_server.CORE_FIELDS))
        statuses = {f["review_status"] for f in doc["fields"].values()}
        self.assertTrue(statuses <= {"OK", "REVIEW_REQUIRED", "SOURCE_CHECK_REQUIRED"} and statuses, statuses)
        self.assertTrue(doc["fields"]["ingredients"]["value"])  # 저장된 val 출력이 실제로 실렸다
        self.assertNotIn("source_text", doc)

        self.assertEqual((out["confirm"]["saved_rows"], out["confirm"]["confirmed_fields"]), (1, ["product_name"]))
        after = out["after"]
        self.assertEqual(after["confirmed_fields"], ["product_name"])
        self.assertTrue(after["fields"]["product_name"]["confirmed"]["confirmed_value"]["value"].endswith("(확정)"))
        self.assertEqual(after["fields"]["product_name"]["value"], out["doc"]["fields"]["product_name"]["value"])  # 모델 값은 그대로
        self.assertTrue(after["source_text"])
        self.assertTrue(out["bad"][0] and "스키마" in out["bad"][1], out["bad"])  # source_status 없는 신호어는 저장 전에 막는다

        conn = self.main.db()
        try:
            counts = {t: self.count(conn, t) for t in ("msds_documents", "msds_ingredients", "msds_classifications",
                                                       "msds_hazard_statements", "msds_reviews", "extraction_jobs")}
            review = conn.execute("SELECT field_path, extracted_value, confirmed_value FROM msds_reviews").fetchone()
        finally:
            conn.close()
        self.assertEqual((counts["msds_documents"], counts["msds_reviews"], counts["extraction_jobs"]), (1, 1, 1))
        self.assertTrue(counts["msds_ingredients"] and counts["msds_classifications"] and counts["msds_hazard_statements"], counts)
        self.assertEqual(review["field_path"], "product_name")
        self.assertTrue(json.loads(review["confirmed_value"])["value"].endswith("(확정)"))


if __name__ == "__main__":
    unittest.main()
