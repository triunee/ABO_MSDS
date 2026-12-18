"""추출 서버 측정 스크립트(scripts/bench_extract.py) — 문서 제한과 비교표. 서버는 켜지 않는다."""
import argparse
import contextlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import bench_extract as bench  # noqa: E402


class PdfTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        for doc_id in bench.val_ids():
            (self.dir / f"{doc_id}.pdf").write_bytes(b"%PDF-" + doc_id.encode())

    def test_only_val(self):
        self.assertEqual(list(bench.load_pdfs(self.dir, False)), bench.val_ids())
        (self.dir / "SECRET-NAME.PDF").write_bytes(b"%PDF-")
        with self.assertRaises(SystemExit) as caught:
            bench.load_pdfs(self.dir, True)
        self.assertIn("1개", str(caught.exception))
        self.assertNotIn("SECRET-NAME", str(caught.exception))  # test 문서일 수 있어 이름을 내지 않는다

    def test_missing(self):
        gone = bench.val_ids()[0]
        (self.dir / f"{gone}.pdf").unlink()
        with self.assertRaisesRegex(SystemExit, gone):
            bench.load_pdfs(self.dir, False)
        self.assertEqual(len(bench.load_pdfs(self.dir, True)), len(bench.val_ids()) - 1)


class CompareTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)

    def side(self, label, accept, raws, backend="transformers", **conditions):
        folder = self.dir / label
        folder.mkdir()
        rows = [{"label": label, "phase": "warmup", "round": 0, "doc_id": "A", "status": "succeeded", "accept_s": 99.0, "total_s": 99.0}]
        for n, (doc_id, raw) in enumerate(raws, 1):
            rows.append({"label": label, "phase": "single", "round": n, "doc_id": doc_id, "status": "succeeded", "accept_s": accept,
                         "total_s": float(n), "inference_s": 1.0, "raw_sha256": raw})
        rows.append({"label": label, "phase": "single", "round": 1, "doc_id": "C", "status": 422, "accept_s": 50.0, "total_s": 50.0})
        bench.write_csv(folder / "requests.csv", rows, bench.REQUEST_FIELDS)
        bench.write_csv(folder / "probes.csv", [{"phase": "concurrent", "ok": True, "seconds": 0.5, "gpu_mb": 7000},
                                                {"phase": "concurrent", "ok": False, "seconds": 60.0, "gpu_mb": 7100}],
                        ("phase", "ok", "seconds", "gpu_mb"))
        info = {"commit": label * 8, "mode": label, "gpu": "GPU", "python": "3.12", "libraries": {}, "adapter": "a", "prompt_version": "v1",
                "max_new_tokens": 1, "runs": 1, "concurrent": 5, "documents": {"A": "1"}, "modified_files": 0, "backend": backend}
        (folder / "run.json").write_text(json.dumps({"conditions": {**info, **conditions}, "events": {
            "ready_s": 10.0, "api_killed": {"sent": 5, "lost": 2, "duplicated": 0}}}), encoding="utf-8")

    def compare(self):
        with contextlib.redirect_stdout(io.StringIO()) as printed:
            bench.compare(argparse.Namespace(out=self.dir, before="before", after="after"))
        table = {r["항목"]: (r["변경 전"], r["변경 후"]) for r in bench.read_csv(self.dir / "summary.csv")}
        return table, printed.getvalue()

    def test_table(self):
        self.side("before", 20.0, [("A", "x"), ("B", "y"), ("A", "x")])
        self.side("after", 0.2, [("A", "x"), ("B", "z"), ("A", "x")])
        table, text = self.compare()
        self.assertEqual(table["1건씩 · 접수 응답 중앙값"], ("20.0", "0.2"))  # 첫 추론과 실패한 요청은 빠진다
        self.assertEqual(table["1건씩 · 올린 뒤 결과까지 최댓값"], ("3.0", "3.0"))
        self.assertEqual(table["실패한 추출 요청"], ("1", "1"))
        self.assertEqual(table["GET /documents 실패"], ("1", "1"))
        self.assertEqual(table["GET /documents · 동시 추론 중 최댓값"], ("0.5", "0.5"))
        self.assertEqual(table["GPU 메모리 · 추론 중 최대"], ("7100.0", "7100.0"))
        self.assertEqual(table["서버 강제 종료 · 사라진 문서"], ("2", "2"))
        self.assertEqual(table["모델 출력이 전후로 같은 문서"], ("", "1"))
        self.assertIn("출력이 다른 문서:** B, C", text)
        self.assertNotIn("가짜 모델", text)

    def test_fake_is_marked(self):
        self.side("before", 1.0, [("A", "x")], backend="fake")
        self.side("after", 1.0, [("A", "x")], backend="fake")
        self.assertIn("성능 수치가 아니다", self.compare()[1])

    def test_different_conditions_are_refused(self):
        self.side("before", 1.0, [("A", "x")])
        self.side("after", 1.0, [("A", "x")], gpu="다른 GPU")
        with self.assertRaisesRegex(SystemExit, "gpu"):
            self.compare()


if __name__ == "__main__":
    unittest.main()
