"""추론 백엔드(app/backends/) — 고르기, 가짜 모델, 실제 추론 감싸기. GPU · 모델 없이 돈다."""
import http.server
import io
import json
import os
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app import backends, job_queue, main, settings, worker  # noqa: E402
from app.backends.fake import PLACEHOLDER, FakeBackend  # noqa: E402
from app.backends.transformers_backend import TransformersBackend  # noqa: E402
from app.backends.vllm_backend import VllmBackend  # noqa: E402
from app.db import connect  # noqa: E402
from core.schema import check_schema  # noqa: E402
from dbcase import use_test_db  # noqa: E402

VAL = "KR-ITW-001"
KEYS = {"raw", "model_name", "seconds", "input_tokens", "output_tokens", "hit_max_new_tokens", "prompt_version", "base",
        "adapter", "fewshot_doc_ids"}  # 워커가 쓰는 키


def text_of(doc_id):
    return (ROOT / "data" / "text" / f"{doc_id}.txt").read_text(encoding="utf-8")


class SelectTest(unittest.TestCase):
    def get(self, **env):
        backends.get_backend.cache_clear()
        self.addCleanup(backends.get_backend.cache_clear)
        clean = {k: v for k, v in os.environ.items() if not k.startswith("MSDS_")}
        with mock.patch.dict(os.environ, {**clean, **env}, clear=True):
            return backends.get_backend()

    def test_default_is_real_model(self):
        self.assertEqual(self.get().name, "transformers")

    def test_fake_reads_settings(self):
        backend = self.get(MSDS_BACKEND="fake", MSDS_DATA_DIR="data/db/fake", MSDS_FAKE_SECONDS="0.5", MSDS_FAKE_MODE="invalid")
        self.assertEqual((backend.name, backend.seconds, backend.mode), ("fake", 0.5, "invalid"))

    def test_fake_refuses_real_database(self):
        for env in ({}, {"MSDS_DATA_DIR": "data/db"}, {"MSDS_DATA_DIR": "data/db/../db/"}, {"MSDS_DATA_DIR": str(ROOT / "data/db")}):
            with self.subTest(env), self.assertRaisesRegex(RuntimeError, "MSDS_DATA_DIR"):
                self.get(MSDS_BACKEND="fake", **env)

        url = "postgresql://postgres@127.0.0.1:5432/"
        with self.assertRaisesRegex(RuntimeError, "msds_fake"):
            self.get(MSDS_BACKEND="fake", MSDS_DATA_DIR="data/db/fake", MSDS_DATABASE_URL=url + "msds")
        self.get(MSDS_BACKEND="fake", MSDS_DATA_DIR="data/db/fake", MSDS_DATABASE_URL=url + "msds_fake?connect_timeout=1")

    def test_database_address(self):
        good = "postgresql://postgres@db:5432/msds"
        scopes = set()
        for url in ("", good, good + "_fake"):
            with mock.patch.dict(os.environ, {"MSDS_DATABASE_URL": url}):
                self.assertEqual(settings.database_url(), url or None)
                scopes.add(job_queue._scope())
        self.assertEqual(len(scopes), 3)  # DB가 다르면 큐도 다르다
        for url in ("postgresql://u:secret@db/msds", "postgresql://u@db/msds?password=secret", "postgresql://u@db", "mysql://u@db/msds",
                    "/data/msds.sqlite"):
            with mock.patch.dict(os.environ, {"MSDS_DATABASE_URL": url}), self.assertRaises(RuntimeError) as caught:
                settings.database_url()
            self.assertNotIn("secret", str(caught.exception))  # 비밀번호를 로그에 남기지 않는다

    def test_bad_settings_are_rejected(self):
        for env in ({"MSDS_BACKEND": "unknown"}, {"MSDS_BACKEND": "vllm"}, {"MSDS_BACKEND": "vllm", "MSDS_VLLM_URL": "ftp://x/v1"},
                    {"MSDS_BACKEND": "vllm", "MSDS_VLLM_URL": "http://u:pw@x/v1"},
                    {"MSDS_BACKEND": "vllm", "MSDS_VLLM_URL": "http://127.0.0.1:8001/v1", "MSDS_VLLM_GUIDED": "maybe"},
                    {"MSDS_BACKEND": "vllm", "MSDS_VLLM_URL": "http://127.0.0.1:8001/v1", "MSDS_VLLM_TIMEOUT": "0"},
                    {"MSDS_FAKE_SECONDS": "x"}, {"MSDS_FAKE_SECONDS": "-1"}, {"MSDS_FAKE_SECONDS": "nan"},
                    {"MSDS_FAKE_MODE": "x"}):
            with self.subTest(env), self.assertRaises(RuntimeError):
                self.get(**{"MSDS_BACKEND": "fake", "MSDS_DATA_DIR": "data/db/fake", **env})

    def test_vllm_reads_settings(self):
        backend = self.get(
            MSDS_BACKEND="vllm",
            MSDS_VLLM_URL="http://127.0.0.1:8001/v1/",
            MSDS_VLLM_QLORA_MODEL="r4_bf16",
            MSDS_VLLM_GUIDED="1",
            MSDS_VLLM_TIMEOUT="45",
        )
        self.assertEqual(
            (backend.name, backend.base_url, backend.qlora_model, backend.guided, backend.timeout),
            ("vllm", "http://127.0.0.1:8001/v1", "r4_bf16", True, 45.0),
        )


class FakeTest(unittest.TestCase):
    def test_val_text_returns_saved_output(self):
        for model_name, folder in (("qlora", "qlora_r1"), ("base", "base_fs")):
            out = FakeBackend(0).predict(text_of(VAL), model_name)
            self.assertEqual(out["raw"], (ROOT / "outputs" / folder / "val" / f"{VAL}.json").read_text(encoding="utf-8"))
            self.assertEqual(set(out), KEYS)
            self.assertEqual((out["seconds"], out["output_tokens"]), (None, None))  # 성능 수치로 쓰이지 않게

    def test_other_text_returns_labelled_placeholder(self):
        for text in ("처음 보는 문서", text_of("KR-HANIL-002")):  # train 문서도 저장된 출력을 쓰지 않는다
            self.assertEqual(json.loads(FakeBackend(0).predict(text, "qlora")["raw"]), PLACEHOLDER)
        self.assertEqual(check_schema(PLACEHOLDER)[0], True)

    def test_failures(self):
        with self.assertRaises(RuntimeError):
            FakeBackend(0, "error").predict("x", "qlora")
        with self.assertRaises(ValueError):
            json.loads(FakeBackend(0, "invalid").predict("x", "qlora")["raw"])
        with self.assertRaises(ValueError):
            FakeBackend(0).predict("x", "mock")


class TransformersTest(unittest.TestCase):
    def test_passes_through_and_turns_exit_into_error(self):
        from app import model
        with mock.patch.object(model, "predict_detail", return_value={"raw": "{}"}) as call:
            self.assertEqual(TransformersBackend().predict("본문", "base"), {"raw": "{}"})
            call.assert_called_once_with("본문", "base")
        for name, use in (("warm_up", lambda b: b.load()), ("predict_detail", lambda b: b.predict("본문", "qlora"))):
            with mock.patch.object(model, name, side_effect=SystemExit("설정 없음")):
                with self.assertRaisesRegex(RuntimeError, "설정 없음"):
                    use(TransformersBackend())


class ExtractTest(unittest.TestCase):
    """POST /extract → 워커가 백엔드로 처리해 저장하는지. PDF 파싱과 큐만 바꾼다."""

    def extract(self, backend=None, model="qlora"):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        d = Path(tmp.name)
        patch = mock.patch.multiple(main, DB_DIR=d, DB_PATH=d / "msds.sqlite", UPLOADS=d / "uploads", META=d / "meta",
                                    _pdf_pages=lambda _: None, get_text=lambda *_: (text_of(VAL), None))
        patch.start()
        self.addCleanup(patch.stop)
        target = use_test_db(self, main.DB_PATH)
        client = TestClient(main.app)
        with mock.patch.multiple(job_queue, try_send=lambda _: True, worker_state=lambda: "ready"):
            response = client.post("/extract", files={"file": ("a.pdf", io.BytesIO(b"%PDF-1.4"))}, data={"model": model})
            if response.status_code != 202:
                return response.status_code, None
            job_id = response.json()["job"]["id"]
            with mock.patch.object(worker, "get_backend", lambda: backend):
                worker.run(job_id)
        conn = connect(target)
        self.addCleanup(conn.close)
        return client.get(f"/jobs/{job_id}").json(), [r["raw_json"] for r in conn.execute("SELECT raw_json FROM msds_documents")]

    def test_saved_and_labelled(self):
        result, _ = self.extract(FakeBackend(0))
        doc = result["document"]
        self.assertEqual(doc["model_name"], "QLoRA r1 (가짜 모델)")
        self.assertEqual(result["job"]["model_label"], "QLoRA r1")
        self.assertIsNone(doc["generation_seconds"])
        self.assertTrue(doc["extraction"]["product_name"]["value"])

    def test_qlora_label_from_env(self):
        # vLLM에 다른 어댑터를 올렸을 때 표시 이름만 바뀐다. DB의 model_name은 qlora 그대로, val 재생은 r1 그대로
        # extract()의 use_test_db도 os.environ을 patch한다. with 블록으로 감싸면 그쪽 정리가 나중에 돌며
        # 이 값을 되살려 다른 테스트로 새므로, 정리 순서가 거꾸로 되도록 addCleanup으로 먼저 건다
        env = mock.patch.dict(os.environ, {"MSDS_QLORA_LABEL": "QLoRA r4_bf16_full"})
        env.start()
        self.addCleanup(env.stop)
        result, _ = self.extract(FakeBackend(0))
        self.assertEqual(result["document"]["model_name"], "QLoRA r4_bf16_full (가짜 모델)")
        self.assertEqual(result["job"]["model_label"], "QLoRA r4_bf16_full")
        self.assertEqual(result["job"]["model_name"], "qlora")
        self.assertEqual(main.model_label("qlora", replay=True), "QLoRA r1")
        with mock.patch.dict(os.environ, {"MSDS_QLORA_LABEL": "  "}):
            self.assertEqual(main.model_label("qlora"), "QLoRA r1")

    def test_invalid_output_is_kept(self):
        result, raw = self.extract(FakeBackend(0, "invalid"))
        self.assertEqual((result["job"]["status"], result["document"], raw), ("failed", None, ["JSON이 아닌 가짜 출력"]))

    def test_unknown_model_is_rejected(self):
        self.assertEqual(self.extract(model="mock"), (422, None))

    def test_worker_refuses_wrong_backend(self):
        with mock.patch.dict(os.environ, {"MSDS_BACKEND": "unknown"}), mock.patch.object(worker.logging, "basicConfig"), \
                self.assertLogs("msds.worker", "ERROR"):
            backends.get_backend.cache_clear()
            self.addCleanup(backends.get_backend.cache_clear)
            self.assertEqual(worker.main(), 1)


class _MockVllmServer:
    """OpenAI 호환 vLLM HTTP 서버 대역(로컬 루프백 포트)."""

    def __init__(self, models=("qlora", "Qwen/Qwen3-4B"), status=200, finish_reason="stop"):
        self.models = list(models)
        self.status = status
        self.finish_reason = finish_reason
        self.received: list[dict] = []
        self.headers_seen: list[str | None] = []
        owner = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                if self.path == "/v1/models":
                    body = json.dumps({"data": [{"id": m} for m in owner.models]}).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.end_headers()
                    self.wfile.write(body)
                    return
                self.send_response(404)
                self.end_headers()

            def do_POST(self):
                length = int(self.headers.get("Content-Length", "0"))
                payload = json.loads(self.rfile.read(length).decode("utf-8"))
                owner.received.append(payload)
                owner.headers_seen.append(self.headers.get("Authorization"))
                if owner.status != 200:
                    self.send_response(owner.status)
                    self.end_headers()
                    self.wfile.write(b'{"error":"boom"}')
                    return
                resp = {
                    "choices": [{
                        "message": {"role": "assistant", "content": json.dumps(PLACEHOLDER, ensure_ascii=False)},
                        "finish_reason": owner.finish_reason,
                    }],
                    "usage": {"prompt_tokens": 1234, "completion_tokens": 321},
                }
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps(resp, ensure_ascii=False).encode("utf-8"))

        self._srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self._srv.server_address[1]}/v1"
        self._thread = threading.Thread(target=self._srv.serve_forever, daemon=True)

    def __enter__(self):
        self._thread.start()
        return self

    def __exit__(self, *exc):
        self._srv.shutdown()
        self._srv.server_close()


class VllmTest(unittest.TestCase):
    def test_load_and_predict_qlora_and_base_with_guided(self):
        with _MockVllmServer() as srv:
            backend = VllmBackend(srv.url, guided=True, api_key="tok-123")
            backend.load()
            out_q = backend.predict(text_of(VAL), "qlora")
            out_b = backend.predict(text_of(VAL), "base")

            self.assertEqual(set(out_q), KEYS)
            self.assertEqual((out_q["input_tokens"], out_q["output_tokens"], out_q["hit_max_new_tokens"]), (1234, 321, False))
            self.assertEqual(out_q["fewshot_doc_ids"], [])
            self.assertEqual(len(out_b["fewshot_doc_ids"]), 2)
            self.assertEqual(srv.headers_seen, ["Bearer tok-123", "Bearer tok-123"])

            req_q, req_b = srv.received
            self.assertEqual(req_q["model"], "qlora")
            self.assertEqual(req_b["model"], "Qwen/Qwen3-4B")
            self.assertEqual(req_q["temperature"], 0.0)
            self.assertEqual(req_q["chat_template_kwargs"], {"enable_thinking": False})
            self.assertEqual(req_q["response_format"]["type"], "json_schema")
            self.assertIn("product_name", req_q["response_format"]["json_schema"]["schema"]["properties"])
            # qlora는 system+user 2메시지, base는 fewshot 2쌍 포함 6메시지
            self.assertEqual(len(req_q["messages"]), 2)
            self.assertEqual(len(req_b["messages"]), 6)

    def test_finish_reason_length_and_errors(self):
        with _MockVllmServer(finish_reason="length") as srv:
            out = VllmBackend(srv.url, guided=False).predict(text_of(VAL), "qlora")
            self.assertTrue(out["hit_max_new_tokens"])
            self.assertNotIn("response_format", srv.received[0])

        with _MockVllmServer(models=("other-model",)) as srv:
            with self.assertRaisesRegex(RuntimeError, "기대한 모델"):
                VllmBackend(srv.url).load()

        with _MockVllmServer(status=500) as srv:
            with self.assertRaisesRegex(RuntimeError, "HTTP 500"):
                VllmBackend(srv.url).predict(text_of(VAL), "qlora")


if __name__ == "__main__":
    unittest.main()
