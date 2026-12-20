"""PR-D 회귀 테스트 — GET /health · eval/infer_vllm.py · eval/cv95_report.py (GPU 없이 실행).

  python3 test/test_cv95.py -v
"""
from __future__ import annotations

import http.server
import json
import shutil
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import eval.cv95_report as cv95  # noqa: E402
import eval.infer_vllm as iv  # noqa: E402
import scripts.prepare_case_a_data as pca  # noqa: E402
from app import job_queue, main  # noqa: E402
from dbcase import use_test_db  # noqa: E402

FIX = ROOT / "test" / "fixtures"


class _EchoGoldVllm:
    """요청이 오면 미리 지정한 JSON을 돌려주는 테스트용 vLLM 대역."""

    def __init__(self, responses: list[str]):
        self.responses = list(responses)
        self.received: list[dict] = []
        owner = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                n = int(self.headers.get("Content-Length", "0"))
                payload = json.loads(self.rfile.read(n).decode("utf-8"))
                owner.received.append(payload)
                idx = min(len(owner.received) - 1, len(owner.responses) - 1)
                body = {
                    "choices": [{"message": {"role": "assistant", "content": owner.responses[idx]}, "finish_reason": "stop"}],
                    "usage": {"prompt_tokens": 500, "completion_tokens": 120},
                }
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps(body, ensure_ascii=False).encode("utf-8"))

        self._srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self._srv.server_address[1]}/v1"
        self._thread = threading.Thread(target=self._srv.serve_forever, daemon=True)

    def __enter__(self):
        self._thread.start()
        return self

    def __exit__(self, *exc):
        self._srv.shutdown()
        self._srv.server_close()


class HealthEndpointTest(unittest.TestCase):
    def test_health_returns_ok(self):
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            with mock.patch.multiple(main, DB_DIR=tmp, DB_PATH=tmp / "msds.sqlite", UPLOADS=tmp / "uploads", META=tmp / "meta"):
                use_test_db(self, main.DB_PATH)
                client = TestClient(main.app)
                with mock.patch.object(job_queue, "worker_state", lambda: "ready"):
                    resp = client.get("/health")
                self.assertEqual(resp.status_code, 200)
                self.assertEqual(resp.json(), {"status": "ok", "db": "ok", "worker": "ready"})


class InferVllmAndCv95ReportTest(unittest.TestCase):
    def _build_fixture_case_a(self, root: Path):
        rows = pca.read_csv(FIX / "splits.csv")
        pub_groups = {"GSC", "HANIL", "HENKEL", "KUMHO", "OCI"}
        pub_rows = [r for r in rows if r["split_group"] in pub_groups]
        ext_rows = [r for r in rows if r["split_group"] not in pub_groups]
        pub_splits = root / "pub_splits.csv"
        pca.write_csv(pub_splits, pub_rows, pca.SPLITS_COLUMNS)

        extra = root / "extra"
        (extra / "text").mkdir(parents=True)
        (extra / "labels").mkdir(parents=True)
        sub_rows, grp_rows = [], []
        for idx, r in enumerate(ext_rows):
            ext_id = f"KR-EXT{idx}-{idx:03d}"
            shutil.copy2(FIX / "text" / f"{r['doc_id']}.txt", extra / "text" / f"{ext_id}.txt")
            shutil.copy2(FIX / "labels" / f"{r['doc_id']}.json", extra / "labels" / f"{ext_id}.json")
            sub_rows.append({"doc_id": ext_id, "subset": r["form"]})
            grp_rows.append({"doc_id": ext_id, "group": f"EXTGRP_{r['split_group']}"})
        pca.write_csv(extra / "subset.csv", sub_rows, ("doc_id", "subset"))
        pca.write_csv(extra / "groups.csv", grp_rows, ("doc_id", "group"))

        data_root = root / "case_a"
        current_pub = [r["doc_id"] for r in pub_rows if r["form"] == "현행"]
        pca.prepare(
            extra, data_root,
            public_splits=pub_splits, public_text=FIX / "text", public_labels=FIX / "labels",
            skip_manifest=True, fewshot_ids_default=current_pub[:2], k=3, seed=42,
        )
        return data_root, [r["doc_id"] for r in sub_rows]

    def test_infer_vllm_and_report_aggregate_without_leaking_ids(self):
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            data_root, ext_ids = self._build_fixture_case_a(tmp)
            out_root = tmp / "outputs"
            sample_json = (FIX / "labels" / "KR-GSC-001.json").read_text(encoding="utf-8")

            with _EchoGoldVllm([sample_json]) as srv:
                # fold0을 infer_vllm로 2회 호출해 guided + resume 확인
                rec1 = iv.run_infer(
                    vllm_url=srv.url, model="r4_bf16",
                    splits_csv=data_root / "fold0" / "splits.csv", split="val",
                    text_dir=data_root / "all" / "text", label_dir=data_root / "all" / "labels",
                    out_dir=out_root / "r4_bf16" / "fold0", guided=True, workers=2,
                )
                self.assertGreater(rec1["n_generated"], 0)
                self.assertEqual(srv.received[0]["response_format"]["type"], "json_schema")
                self.assertEqual(srv.received[0]["chat_template_kwargs"], {"enable_thinking": False})

                # 같은 폴더 재실행 시 이미 생성된 문서는 건너뜀
                rec2 = iv.run_infer(
                    vllm_url=srv.url, model="r4_bf16",
                    splits_csv=data_root / "fold0" / "splits.csv", split="val",
                    text_dir=data_root / "all" / "text", label_dir=data_root / "all" / "labels",
                    out_dir=out_root / "r4_bf16" / "fold0", guided=True, workers=2,
                )
                self.assertEqual(rec2["n_generated"], 0)

            # cv95_report: base_fs(모두 깨진 출력) vs r4_bf16(정답 그대로) → 집계 파일 생성 + 문서 ID 비노출
            folds = pca.read_csv(data_root / "folds.csv")
            for row in folds:
                doc_id, f = row["doc_id"], row["fold"]
                for cond, content in (
                    ("base_fs", "not-json"),
                    ("r4_bf16", (data_root / "all" / "labels" / f"{doc_id}.json").read_text(encoding="utf-8")),
                ):
                    p = out_root / cond / f"fold{f}" / f"{doc_id}.json"
                    p.parent.mkdir(parents=True, exist_ok=True)
                    p.write_text(content, encoding="utf-8")

            rep_dir = tmp / "report"
            summary = cv95.generate_report(
                data_root, out_root, rep_dir, ["base_fs", "r4_bf16"], repair="v2", n_boot=200, seed=42,
            )
            self.assertEqual(summary["n_docs"], 7)
            self.assertEqual(summary["verdicts"]["r4_bf16 vs base_fs"], "개선 확인")
            for name in ("report.md", "scores.csv", "paired.csv"):
                text = (rep_dir / name).read_text(encoding="utf-8")
                for ext_id in ext_ids:
                    self.assertNotIn(ext_id, text)
                self.assertNotIn("EXTGRP_", text)

    def test_report_custom_baseline_and_title_for_scale_comparison(self):
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            data_root, ext_ids = self._build_fixture_case_a(tmp)
            out_root = tmp / "outputs"
            folds = pca.read_csv(data_root / "folds.csv")
            for row in folds:
                doc_id, f = row["doc_id"], row["fold"]
                gold = (data_root / "all" / "labels" / f"{doc_id}.json").read_text(encoding="utf-8")
                for cond, content in (
                    ("qwen3_4b_fs", "not-json"),
                    ("qwen3_8b_fs", gold),
                    ("qwen3_14b_fs", gold),
                ):
                    p = out_root / cond / f"fold{f}" / f"{doc_id}.json"
                    p.parent.mkdir(parents=True, exist_ok=True)
                    p.write_text(content, encoding="utf-8")

            rep_dir = tmp / "scale_report"
            summary = cv95.generate_report(
                data_root,
                out_root,
                rep_dir,
                ["qwen3_4b_fs", "qwen3_8b_fs", "qwen3_14b_fs"],
                baseline="qwen3_4b_fs",
                title="Qwen3 체급별 Few-shot 95건 비교 결과",
                n_boot=200,
                seed=42,
            )
            self.assertEqual(summary["verdicts"]["qwen3_8b_fs vs qwen3_4b_fs"], "개선 확인")
            self.assertEqual(summary["verdicts"]["qwen3_14b_fs vs qwen3_4b_fs"], "개선 확인")
            report_text = (rep_dir / "report.md").read_text(encoding="utf-8")
            self.assertTrue(report_text.startswith("# Qwen3 체급별 Few-shot 95건 비교 결과\n"))
            for ext_id in ext_ids:
                self.assertNotIn(ext_id, report_text)


if __name__ == "__main__":
    unittest.main()
