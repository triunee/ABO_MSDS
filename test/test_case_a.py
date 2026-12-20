"""PR-A 회귀 테스트 — bf16 LoRA 설정 · allow_no_val · merge_bf16 가드 · Case A 5-fold 빌더(GPU 없이 실행).

  python3 test/test_case_a.py -v
"""
from __future__ import annotations

import csv
import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import pipeline.merge_bf16 as mb  # noqa: E402
import pipeline.train_qlora as tq  # noqa: E402
import scripts.prepare_case_a_data as pca  # noqa: E402
from core.prompt import PROMPTS  # noqa: E402

FIX = ROOT / "test" / "fixtures"


class Bf16ConfigTest(unittest.TestCase):
    def test_r4_bf16_config_values(self):
        cfg = tq.load_config(ROOT / "pipeline" / "configs" / "r4_bf16.yaml")
        self.assertEqual(cfg["quantization"], "none")
        self.assertEqual(
            cfg["target_modules"],
            ["q_proj", "k_proj", "v_proj", "o_proj", "gate_proj", "up_proj", "down_proj"],
        )
        self.assertEqual(cfg["learning_rate"], 1.0e-4)
        self.assertEqual(cfg["weight_decay"], 0.01)
        self.assertEqual(cfg["num_epochs"], 2)
        self.assertFalse(cfg["allow_no_val"])
        # r1 기본값 유지 확인
        r1 = tq.load_config(tq.BASE_CONFIG)
        self.assertEqual(r1["quantization"], "nf4")
        self.assertFalse(r1["allow_no_val"])

    def test_invalid_quantization_raises(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "bad.yaml"
            p.write_text("quantization: int8\n", encoding="utf-8")
            with self.assertRaises(ValueError):
                tq.load_config(p)

    def test_allow_no_val_precheck(self):
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            splits = tmp / "splits.csv"
            with open(splits, "w", encoding="utf-8", newline="") as f:
                w = csv.writer(f, lineterminator="\n")
                w.writerow(["doc_id", "split", "lang", "form", "manufacturer", "split_group", "note"])
                w.writerow(["KR-NOROO-004", "train", "ko", "구서식", "노루", "NOROO", ""])
                w.writerow(["KR-OCI-005", "train", "ko", "현행", "OCI", "OCI", ""])
            train_jsonl = tmp / "train.jsonl"
            val_jsonl = tmp / "val.jsonl"
            msgs = [{"role": "system", "content": PROMPTS["v1"]}]
            train_jsonl.write_text(
                "".join(json.dumps({"doc_id": x, "variant": "orig", "messages": msgs}, ensure_ascii=False) + "\n"
                        for x in ("KR-NOROO-004", "KR-OCI-005")),
                encoding="utf-8",
            )
            val_jsonl.write_text("", encoding="utf-8")
            report = tmp / "build_report.json"
            rep = {
                "args": {"label_dir": str(FIX / "labels")},
                "inputs": {
                    "splits_sha256": tq.sha256(splits),
                    "train_labels_sha256": tq._labels_sha(FIX / "labels", train_jsonl),
                },
                "splits": {
                    "train": {
                        "jsonl": {"sha256": tq.sha256(train_jsonl)},
                        "docs": 2, "examples": 2, "multiplier_incl_orig": 1,
                        "variants": {}, "by_form": {}, "docs_with": {}, "examples_with": {},
                    },
                    "val": {"jsonl": {"sha256": tq.sha256(val_jsonl)}},
                },
            }
            report.write_text(json.dumps(rep), encoding="utf-8")

            # 기본(allow_no_val=False)은 빈 val에서 중단
            with self.assertRaises(SystemExit):
                tq.precheck(train_jsonl, val_jsonl, report, "v1", splits, allow_no_val=False)

            # allow_no_val=True이면 val 0건일 때 통과
            aug = tq.precheck(train_jsonl, val_jsonl, report, "v1", splits, allow_no_val=True)
            self.assertTrue(aug["matches_train_jsonl"])

            # splits.csv에 val 행이 있는데 val.jsonl이 비면 allow_no_val=True여도 중단
            with open(splits, "a", encoding="utf-8", newline="") as f:
                csv.writer(f, lineterminator="\n").writerow(["KR-HANIL-001", "val", "ko", "현행", "한일", "HANIL", ""])
            with self.assertRaises(SystemExit) as cm:
                tq.precheck(train_jsonl, val_jsonl, report, "v1", splits, allow_no_val=True)
            self.assertIn("val 문서가 1건", str(cm.exception))


class MergeBf16GuardTest(unittest.TestCase):
    def test_adapter_quantization_guard(self):
        with tempfile.TemporaryDirectory() as d:
            run_dir = Path(d) / "run"
            adapter = run_dir / "adapter"
            adapter.mkdir(parents=True)
            # adapter_config.json 없음 → 거부
            with self.assertRaises(ValueError):
                mb.check_adapter_for_bf16_merge(adapter)

            (adapter / "adapter_config.json").write_text("{}", encoding="utf-8")
            # nf4 어댑터 → 기본 거부, force=True만 허용
            (run_dir / "config.json").write_text(json.dumps({"config": {"quantization": "nf4"}}), encoding="utf-8")
            with self.assertRaises(ValueError):
                mb.check_adapter_for_bf16_merge(adapter)
            mb.check_adapter_for_bf16_merge(adapter, force=True)

            # none(bf16) 어댑터 → 통과
            (run_dir / "config.json").write_text(
                json.dumps({"name": "r4_bf16", "config": {"quantization": "none"}}),
                encoding="utf-8",
            )
            meta = mb.check_adapter_for_bf16_merge(adapter)
            self.assertEqual(meta["name"], "r4_bf16")

    def test_out_dir_guard_and_hash(self):
        # 저장소 루트 아래(runs/ 밖) 거부
        with self.assertRaises(ValueError):
            mb.check_out_dir(ROOT / "data" / "merged_bad")
        with tempfile.TemporaryDirectory() as d:
            out = Path(d) / "merged"
            self.assertEqual(mb.check_out_dir(out), out.resolve())
            out.mkdir()
            (out / "model.safetensors").write_bytes(b"fake-weights")
            (out / "config.json").write_text("{}", encoding="utf-8")
            with self.assertRaises(ValueError):
                mb.check_out_dir(out, overwrite=False)
            self.assertEqual(mb.check_out_dir(out, overwrite=True), out.resolve())
            hashes = mb.hash_merged_weights(out)
            self.assertIn("model.safetensors", hashes)
            self.assertIn("config.json", hashes)
            meta = mb.build_merge_meta("Qwen/Qwen3-4B", "rev1", "rev1", Path("/tmp/a"), "a" * 64, {}, hashes)
            self.assertEqual(meta["merge_mode"], "bf16")
            self.assertEqual(meta["merged_files_sha256"], hashes)


class PrepareCaseATest(unittest.TestCase):
    def _make_synthetic_dirs(self, root: Path):
        """fixture를 공개 5건(현행 4 · 수입품 1) + 외부 3건(제조사 그룹 비중복 2그룹)으로 구성한다."""
        rows = pca.read_csv(FIX / "splits.csv")
        pub_groups = {"GSC", "HANIL", "HENKEL", "KUMHO", "OCI"}
        pub_rows = [r for r in rows if r["split_group"] in pub_groups]
        ext_rows = [r for r in rows if r["split_group"] not in pub_groups]  # NOROO 2건

        pub_splits = root / "pub_splits.csv"
        pca.write_csv(pub_splits, pub_rows, pca.SPLITS_COLUMNS)

        extra = root / "extra_newtest"
        (extra / "text").mkdir(parents=True)
        (extra / "labels").mkdir(parents=True)
        subset_rows, group_rows = [], []
        for idx, r in enumerate(ext_rows):
            ext_id = f"KR-EXT{idx}-{idx:03d}"
            shutil.copy2(FIX / "text" / f"{r['doc_id']}.txt", extra / "text" / f"{ext_id}.txt")
            shutil.copy2(FIX / "labels" / f"{r['doc_id']}.json", extra / "labels" / f"{ext_id}.json")
            subset_rows.append({"doc_id": ext_id, "subset": r["form"]})
            group_rows.append({"doc_id": ext_id, "group": f"EXTGRP_{r['split_group']}"})
        # 외부 그룹 하나 더 추가(내용을 약간 바꿔 팀 봉인과 무관하게)
        extra_src = pub_rows[0]
        ext_id = "KR-EXT2-002"
        (extra / "text" / f"{ext_id}.txt").write_text(
            (FIX / "text" / f"{extra_src['doc_id']}.txt").read_text(encoding="utf-8") + "\n",
            encoding="utf-8",
        )
        shutil.copy2(FIX / "labels" / f"{extra_src['doc_id']}.json", extra / "labels" / f"{ext_id}.json")
        subset_rows.append({"doc_id": ext_id, "subset": "현행"})
        group_rows.append({"doc_id": ext_id, "group": "EXTGRP_EXTRA"})

        pca.write_csv(extra / "subset.csv", subset_rows, ("doc_id", "subset"))
        pca.write_csv(extra / "groups.csv", group_rows, ("doc_id", "group"))
        current_pub = [r["doc_id"] for r in pub_rows if r["form"] == "현행"]
        return pub_splits, extra, [r["doc_id"] for r in pub_rows], current_pub[:2], [r["doc_id"] for r in subset_rows]

    def test_refuses_out_dir_inside_repo(self):
        with tempfile.TemporaryDirectory() as d:
            pub_splits, extra, _, fs_ids, _ = self._make_synthetic_dirs(Path(d))
            with self.assertRaises(ValueError) as cm:
                pca.prepare(
                    extra, ROOT / "data" / "case_a_bad",
                    public_splits=pub_splits, public_text=FIX / "text", public_labels=FIX / "labels",
                    skip_manifest=True, fewshot_ids_default=fs_ids, k=3,
                )
            self.assertIn("저장소 밖", str(cm.exception))

    def test_refuses_group_overlap_and_team_sealed_hash(self):
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            pub_splits, extra, _, fs_ids, _ = self._make_synthetic_dirs(tmp)

            # 그룹 겹침 거부
            grp = pca.read_csv(extra / "groups.csv")
            grp[0]["group"] = "GSC"
            pca.write_csv(extra / "groups.csv", grp, ("doc_id", "group"))
            with self.assertRaises(ValueError) as cm:
                pca.prepare(
                    extra, tmp / "out_overlap",
                    public_splits=pub_splits, public_text=FIX / "text", public_labels=FIX / "labels",
                    skip_manifest=True, fewshot_ids_default=fs_ids, k=3,
                )
            self.assertIn("split_group", str(cm.exception))

            # 그룹 복구 후 팀 봉인 해시 충돌 거부
            grp[0]["group"] = "EXTGRP_CLEAN"
            pca.write_csv(extra / "groups.csv", grp, ("doc_id", "group"))
            fake_team = tmp / "team_manifest.csv"
            first_txt = sorted((extra / "text").glob("*.txt"))[0]
            pca.write_csv(fake_team, [{"kind": "text", "sha256": pca.sha256_file(first_txt)}], ("kind", "sha256"))
            with self.assertRaises(ValueError) as cm:
                pca.prepare(
                    extra, tmp / "out_sealed",
                    public_splits=pub_splits, public_text=FIX / "text", public_labels=FIX / "labels",
                    skip_manifest=True, team_manifest=fake_team, fewshot_ids_default=fs_ids, k=3,
                )
            self.assertIn("팀 test 봉인", str(cm.exception))

    def test_end_to_end_prepare_and_precheck(self):
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            pub_splits, extra, pub_ids, fs_ids, ext_ids = self._make_synthetic_dirs(tmp)
            out = tmp / "case_a_out"
            manifest = pca.prepare(
                extra, out,
                public_splits=pub_splits, public_text=FIX / "text", public_labels=FIX / "labels",
                skip_manifest=True, fewshot_ids_default=fs_ids,
                k=3, seed=42, build_jsonl=True, renderers=1, secret=0, no_tokens=True,
            )
            self.assertEqual(manifest["counts"]["total_docs"], 8)
            self.assertEqual(manifest["counts"]["public_docs"], 5)
            self.assertEqual(manifest["counts"]["extra_docs"], 3)
            self.assertEqual(manifest["counts"]["total_groups"], 7)

            # manifest.json에 외부 문서 ID · 제조사 그룹명이 절대 노출되지 않아야 함
            manifest_text = (out / "manifest.json").read_text(encoding="utf-8")
            for ext_id in ext_ids:
                self.assertNotIn(ext_id, manifest_text)
            self.assertNotIn("EXTGRP_", manifest_text)

            # full/은 allow_no_val=True로 precheck 통과
            full_aug = tq.precheck(
                out / "full" / "train.jsonl",
                out / "full" / "val.jsonl",
                out / "full" / "build_report.json",
                "v1",
                out / "full" / "splits.csv",
                allow_no_val=True,
            )
            self.assertEqual(full_aug["docs"], 8)

            # 각 fold는 그룹 겹침 0 + few-shot이 val에 없고 + 일반 precheck 통과
            seen_val = set()
            for i in range(3):
                fdir = out / f"fold{i}"
                frows = pca.read_csv(fdir / "splits.csv")
                tr_groups = {r["split_group"] for r in frows if r["split"] == "train"}
                va_groups = {r["split_group"] for r in frows if r["split"] == "val"}
                self.assertFalse(tr_groups & va_groups)
                va_ids = {r["doc_id"] for r in frows if r["split"] == "val"}
                seen_val |= va_ids
                fs = json.loads((fdir / "fewshot.json").read_text(encoding="utf-8"))["fewshot_doc_ids"]
                self.assertFalse(set(fs) & va_ids)
                self.assertTrue(set(fs) <= set(pub_ids))
                tq.precheck(
                    fdir / "train.jsonl", fdir / "val.jsonl",
                    fdir / "build_report.json", "v1", fdir / "splits.csv",
                )
            self.assertEqual(seen_val, set(pub_ids) | set(ext_ids))


if __name__ == "__main__":
    unittest.main()
