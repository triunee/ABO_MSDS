"""[양세윤] Case A(95건 · 52개 제조사 그룹) 외부 학습 · 5-fold CV 작업 폴더 생성기.

공개 저장소의 train · val 45건(data/)과 평가가 끝난 외부 newtest 50건(<NEWTEST_ROOT>)을
**저장소 밖** 작업 폴더에 합쳐 5-fold 그룹 CV 분할과 전체 학습 분할을 만든다.

  python3 scripts/prepare_case_a_data.py \
      --extra-dir <NEWTEST_ROOT> \
      --extra-key-file <NEWTEST_KEY_FILE> \
      --out-dir /workspace/case_a_data \
      --build-jsonl --renderers 3 --secret 1

안전장치:
- --out-dir이 저장소 내부이면 즉시 거부한다(newtest 텍스트 · 정답이 git 작업 트리에 들어가지 않게).
- --extra-dir은 cv/newtest/test_manifest.csv와 봉인 대조한다(label · subset · group 평문 sha256,
  --extra-key-file이 있으면 text_hmac까지 대조).
- report/test_manifest.csv(팀 test 봉인 해시)와 텍스트 · 정답 해시가 하나라도 겹치면 거부한다.
- 공개 45건과 외부 50건 사이에 doc_id 또는 split_group이 겹치면 거부한다.
- 화면 출력과 manifest.json에는 문서 수 · 그룹 수 · 서식 분포 · 해시만 남기고, 문서 ID · 제조사명은 적지 않는다.
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import shutil
import subprocess
import sys
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core.prompt import DEFAULT_PROMPT, PROMPTS  # noqa: E402
from core.schema import check_schema  # noqa: E402
from eval.cv import FEWSHOT_JSON, assign_folds  # noqa: E402
from eval.seal import MANIFEST as TEAM_MANIFEST, outside_repo, read_key, verify as verify_seal  # noqa: E402

NEWTEST_MANIFEST = ROOT / "cv" / "newtest" / "test_manifest.csv"
PUBLIC_SPLITS = ROOT / "data" / "splits.csv"
PUBLIC_TEXT = ROOT / "data" / "text"
PUBLIC_LABELS = ROOT / "data" / "labels"
SPLITS_COLUMNS = ("doc_id", "split", "lang", "form", "manufacturer", "split_group", "note")
FOLDS_COLUMNS = ("doc_id", "fold", "form", "split_group", "source")


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    return sha256_bytes(Path(path).read_bytes())


def read_csv(path: Path) -> list[dict[str, str]]:
    with open(path, encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def write_csv(path: Path, rows: list[dict], columns: tuple[str, ...]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=columns, lineterminator="\n")
        w.writeheader()
        w.writerows(rows)


def load_team_sealed_hashes(manifest_path: Path) -> set[str]:
    if not manifest_path.is_file():
        raise ValueError(f"팀 test 봉인 기록을 찾을 수 없습니다: {manifest_path}")
    hashes = set()
    for row in read_csv(manifest_path):
        if row.get("kind") in ("label", "text") and row.get("sha256"):
            hashes.add(row["sha256"].strip())
    if not hashes:
        raise ValueError(f"팀 test 봉인 기록이 비었습니다: {manifest_path}")
    return hashes


def verify_extra_manifest(extra_dir: Path, manifest_path: Path, key_file: Path | None) -> dict:
    """외부 newtest 폴더를 봉인 기록과 대조한다."""
    paths = {
        "label": extra_dir / "labels",
        "text": extra_dir / "text",
        "subset": extra_dir / "subset.csv",
        "group": extra_dir / "groups.csv",
    }
    for kind, p in paths.items():
        if not p.exists():
            raise ValueError(f"외부 자료에 {kind} 경로가 없습니다: {p}")

    verified = {}
    for kind in ("label", "subset", "group"):
        ok, problems, _ = verify_seal(kind, paths[kind], manifest_path=manifest_path, key=None)
        if not ok:
            raise ValueError(f"외부 자료 {kind} 봉인 불일치: {'; '.join(problems)}")
        verified[kind] = "sha256_ok"

    if key_file is not None:
        key = read_key(key_file)
        ok, problems, _ = verify_seal("text", paths["text"], manifest_path=manifest_path, key=key)
        if not ok:
            raise ValueError(f"외부 자료 text(HMAC) 봉인 불일치: {'; '.join(problems)}")
        verified["text"] = "hmac_ok"
    else:
        ok, problems, _ = verify_seal("text", paths["text"], manifest_path=manifest_path, key=None)
        verified["text"] = "sha256_ok" if ok else "skipped_hmac_key_not_provided"
    return verified


def load_public_docs(splits_csv: Path, text_dir: Path, label_dir: Path) -> dict[str, dict]:
    docs: dict[str, dict] = {}
    for r in read_csv(splits_csv):
        if r["split"] not in ("train", "val"):
            continue
        d = r["doc_id"]
        txt, lab = text_dir / f"{d}.txt", label_dir / f"{d}.json"
        if not txt.is_file() or not lab.is_file():
            raise ValueError(f"공개 자료 파일 누락: {d}")
        docs[d] = {
            "doc_id": d,
            "lang": r.get("lang") or "ko",
            "form": r["form"],
            "manufacturer": r.get("manufacturer") or r["split_group"],
            "split_group": r["split_group"],
            "source": "public",
            "text_path": txt,
            "label_path": lab,
        }
    return docs


def load_extra_docs(extra_dir: Path) -> dict[str, dict]:
    subset_rows = {r["doc_id"]: r["subset"] for r in read_csv(extra_dir / "subset.csv")}
    group_rows = {r["doc_id"]: r["group"] for r in read_csv(extra_dir / "groups.csv")}
    if set(subset_rows) != set(group_rows):
        raise ValueError(f"외부 subset.csv({len(subset_rows)})와 groups.csv({len(group_rows)})의 문서 집합이 다릅니다.")
    docs: dict[str, dict] = {}
    for d in sorted(subset_rows):
        txt, lab = extra_dir / "text" / f"{d}.txt", extra_dir / "labels" / f"{d}.json"
        if not txt.is_file() or not lab.is_file():
            raise ValueError(f"외부 자료 파일 누락(건수 검증 실패): text={txt.is_file()}, label={lab.is_file()}")
        docs[d] = {
            "doc_id": d,
            "lang": "ko",
            "form": subset_rows[d],
            "manufacturer": group_rows[d],
            "split_group": group_rows[d],
            "source": "extra",
            "text_path": txt,
            "label_path": lab,
        }
    return docs


def check_disjoint_and_valid(public_docs: dict[str, dict], extra_docs: dict[str, dict], team_hashes: set[str]) -> None:
    doc_overlap = set(public_docs) & set(extra_docs)
    if doc_overlap:
        raise ValueError(f"공개 자료와 외부 자료의 doc_id가 {len(doc_overlap)}건 겹칩니다.")
    pub_groups = {r["split_group"] for r in public_docs.values()}
    ext_groups = {r["split_group"] for r in extra_docs.values()}
    grp_overlap = pub_groups & ext_groups
    if grp_overlap:
        raise ValueError(f"공개 자료와 외부 자료의 split_group이 {len(grp_overlap)}개 겹칩니다.")

    bad_schema = 0
    team_hits = 0
    for r in (*public_docs.values(), *extra_docs.values()):
        txt_bytes = r["text_path"].read_bytes()
        lab_bytes = r["label_path"].read_bytes()
        if sha256_bytes(txt_bytes) in team_hashes or sha256_bytes(lab_bytes) in team_hashes:
            team_hits += 1
        ok, _ = check_schema(json.loads(lab_bytes.decode("utf-8")))
        if not ok:
            bad_schema += 1
    if team_hits:
        raise ValueError(f"팀 test 봉인 자료와 해시가 겹치는 문서가 {team_hits}건 있습니다.")
    if bad_schema:
        raise ValueError(f"스키마 검사를 통과하지 못한 정답이 {bad_schema}건 있습니다.")


def run_build_jsonl(
    splits_csv: Path,
    text_dir: Path,
    label_dir: Path,
    out_dir: Path,
    seed: int,
    renderers: int,
    secret: int,
    prompt: str,
    no_tokens: bool,
) -> None:
    cmd = [
        sys.executable,
        str(ROOT / "pipeline" / "build_jsonl.py"),
        "--splits", str(splits_csv),
        "--text-dir", str(text_dir),
        "--label-dir", str(label_dir),
        "--out-dir", str(out_dir),
        "--seed", str(seed),
        "--renderers", str(renderers),
        "--secret", str(secret),
        "--prompt", prompt,
    ]
    if no_tokens:
        cmd.append("--no-tokens")
    proc = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True)
    if proc.returncode != 0:
        raise RuntimeError(f"build_jsonl 실패({out_dir.name}): {proc.stderr.strip() or proc.stdout.strip()}")


def pick_public_fewshot(public_docs: dict[str, dict], fold_of: dict[str, int], k: int, fixed: list[str]) -> list[str]:
    """fold k의 base_fs 예시 2건(공개 문서에서만 선택, eval/cv.py pick_fewshot과 같은 규칙)."""
    chosen: list[str] = []
    for d in fixed:
        if d in fold_of and fold_of[d] != k:
            chosen.append(d)
            continue
        target_form = public_docs[d]["form"] if d in public_docs else None
        alt = sorted(
            x for x, r in public_docs.items()
            if fold_of[x] != k and (target_form is None or r["form"] == target_form) and x not in fixed and x not in chosen
        )
        if not alt:
            raise ValueError(f"fold {k}: few-shot 예시를 대신할 같은 서식 공개 train 문서가 없습니다.")
        chosen.append(alt[0])
    return chosen


def prepare(
    extra_dir: Path,
    out_dir: Path,
    *,
    public_splits: Path = PUBLIC_SPLITS,
    public_text: Path = PUBLIC_TEXT,
    public_labels: Path = PUBLIC_LABELS,
    extra_manifest: Path = NEWTEST_MANIFEST,
    extra_key_file: Path | None = None,
    skip_manifest: bool = False,
    team_manifest: Path | None = TEAM_MANIFEST,
    fewshot_ids_default: list[str] | None = None,
    k: int = 5,
    seed: int = 42,
    build_jsonl: bool = False,
    renderers: int = 3,
    secret: int = 1,
    prompt: str = DEFAULT_PROMPT,
    no_tokens: bool = False,
    overwrite: bool = False,
) -> dict:
    out = Path(out_dir).resolve()
    extra = Path(extra_dir).resolve()
    if not outside_repo(out):
        raise ValueError(f"--out-dir은 저장소 밖에 두어야 합니다(외부 자료 유출 방지): {out}")
    if not skip_manifest and not outside_repo(extra):
        raise ValueError(f"--extra-dir은 저장소 밖에 두어야 합니다: {extra}")
    if out.exists() and any(out.iterdir()):
        if not overwrite:
            raise ValueError(f"출력 폴더가 이미 존재합니다: {out} (--overwrite로 덮어쓰기)")
        shutil.rmtree(out)

    manifest_status = {"status": "skipped_for_test"}
    if not skip_manifest:
        manifest_status = verify_extra_manifest(extra, extra_manifest, extra_key_file)

    team_hashes = load_team_sealed_hashes(team_manifest) if team_manifest else set()
    public_docs = load_public_docs(public_splits, public_text, public_labels)
    extra_docs = load_extra_docs(extra)
    check_disjoint_and_valid(public_docs, extra_docs, team_hashes)

    combined = {**public_docs, **extra_docs}
    fold_of = assign_folds(combined, k, seed)
    fixed_fewshot = (
        list(fewshot_ids_default)
        if fewshot_ids_default is not None
        else json.loads(FEWSHOT_JSON.read_text(encoding="utf-8"))["fewshot_doc_ids"]
    )

    all_text = out / "all" / "text"
    all_labels = out / "all" / "labels"
    all_text.mkdir(parents=True, exist_ok=True)
    all_labels.mkdir(parents=True, exist_ok=True)
    for d, r in sorted(combined.items()):
        shutil.copy2(r["text_path"], all_text / f"{d}.txt")
        shutil.copy2(r["label_path"], all_labels / f"{d}.json")

    # 전체 학습용 splits.csv (95건 모두 split=train, val 0건)
    full_rows = [
        {
            "doc_id": d, "split": "train", "lang": r["lang"], "form": r["form"],
            "manufacturer": r["manufacturer"], "split_group": r["split_group"], "note": r["source"],
        }
        for d, r in sorted(combined.items())
    ]
    full_splits = out / "full" / "splits.csv"
    write_csv(full_splits, full_rows, SPLITS_COLUMNS)

    # 5-fold 분할표 + fold별 splits.csv · fewshot.json
    fold_rows = [
        {"doc_id": d, "fold": fold_of[d], "form": r["form"], "split_group": r["split_group"], "source": r["source"]}
        for d, r in sorted(combined.items())
    ]
    folds_csv = out / "folds.csv"
    write_csv(folds_csv, fold_rows, FOLDS_COLUMNS)

    fold_stats = []
    for i in range(k):
        fdir = out / f"fold{i}"
        rows_i = [
            {
                "doc_id": d, "split": "val" if fold_of[d] == i else "train", "lang": r["lang"], "form": r["form"],
                "manufacturer": r["manufacturer"], "split_group": r["split_group"], "note": r["source"],
            }
            for d, r in sorted(combined.items())
        ]
        f_splits = fdir / "splits.csv"
        write_csv(f_splits, rows_i, SPLITS_COLUMNS)
        val_docs = [r for d, r in combined.items() if fold_of[d] == i]
        # few-shot은 공개 문서에서 고르는 eval/cv.py 규칙을 유지(외부 문서가 few-shot에 들어가지 않도록)
        fewshot_ids = pick_public_fewshot(public_docs, {d: fold_of[d] for d in public_docs}, i, fixed_fewshot)
        (fdir / "fewshot.json").write_text(
            json.dumps({"fewshot_doc_ids": fewshot_ids, "fold": i}, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        fold_stats.append({
            "fold": i,
            "val_docs": len(val_docs),
            "val_groups": len({r["split_group"] for r in val_docs}),
            "val_public": sum(r["source"] == "public" for r in val_docs),
            "val_extra": sum(r["source"] == "extra" for r in val_docs),
            "val_forms": dict(sorted(Counter(r["form"] for r in val_docs).items())),
            "splits_sha256": sha256_file(f_splits),
        })
        if build_jsonl:
            run_build_jsonl(f_splits, all_text, all_labels, fdir, seed, renderers, secret, prompt, no_tokens)

    if build_jsonl:
        run_build_jsonl(full_splits, all_text, all_labels, out / "full", seed, renderers, secret, prompt, no_tokens)

    # manifest.json에는 문서 ID · 파일명 · 제조사명을 절대 넣지 않는다
    manifest = {
        "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "k": k,
        "seed": seed,
        "extra_manifest_check": manifest_status,
        "counts": {
            "total_docs": len(combined),
            "public_docs": len(public_docs),
            "extra_docs": len(extra_docs),
            "total_groups": len({r["split_group"] for r in combined.values()}),
            "public_groups": len({r["split_group"] for r in public_docs.values()}),
            "extra_groups": len({r["split_group"] for r in extra_docs.values()}),
            "forms": dict(sorted(Counter(r["form"] for r in combined.values()).items())),
        },
        "hashes": {
            "folds_csv_sha256": sha256_file(folds_csv),
            "full_splits_sha256": sha256_file(full_splits),
        },
        "folds": fold_stats,
        "build_jsonl": {"enabled": build_jsonl, "renderers": renderers, "secret": secret, "prompt": prompt} if build_jsonl else None,
    }
    (out / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return manifest


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--extra-dir", type=Path, required=True, help="외부 newtest 폴더(text · labels · subset.csv · groups.csv)")
    ap.add_argument("--out-dir", type=Path, required=True, help="저장소 밖 출력 폴더(예: /workspace/case_a_data)")
    ap.add_argument("--extra-manifest", type=Path, default=NEWTEST_MANIFEST, help="외부 자료 봉인 기록")
    ap.add_argument("--extra-key-file", type=Path, help="외부 자료 text_hmac 검증용 비밀 키 파일")
    ap.add_argument("--skip-manifest", action="store_true", help="봉인 대조 생략(합성 fixture 시험 전용)")
    ap.add_argument("--folds", type=int, default=5)
    ap.add_argument("--seed", type=int, default=42)
    ap.add_argument("--build-jsonl", action="store_true", help="fold0~4와 full의 train/val JSONL까지 함께 생성")
    ap.add_argument("--renderers", type=int, default=3, help="Case A 학습 문서당 렌더러 변형 수(기본 3)")
    ap.add_argument("--secret", type=int, default=1, help="Case A 학습 문서당 영업비밀 변형 수(기본 1)")
    ap.add_argument("--prompt", choices=sorted(PROMPTS), default=DEFAULT_PROMPT)
    ap.add_argument("--no-tokens", action="store_true", help="JSONL 생성 시 토크나이저 길이 측정 생략")
    ap.add_argument("--overwrite", action="store_true", help="기존 --out-dir을 지우고 다시 생성")
    args = ap.parse_args(argv)

    try:
        m = prepare(
            args.extra_dir, args.out_dir,
            extra_manifest=args.extra_manifest,
            extra_key_file=args.extra_key_file,
            skip_manifest=args.skip_manifest,
            k=args.folds, seed=args.seed,
            build_jsonl=args.build_jsonl, renderers=args.renderers, secret=args.secret,
            prompt=args.prompt, no_tokens=args.no_tokens, overwrite=args.overwrite,
        )
    except (ValueError, RuntimeError) as issue:
        print(f"[거부] {issue}", file=sys.stderr)
        return 1
    c = m["counts"]
    print(f"Case A 준비 완료 → {args.out_dir}")
    print(f"  문서 {c['total_docs']}건(공개 {c['public_docs']} + 외부 {c['extra_docs']}) · "
          f"제조사 그룹 {c['total_groups']}개(공개 {c['public_groups']} + 외부 {c['extra_groups']})")
    print("  서식: " + " · ".join(f"{k} {v}" for k, v in c["forms"].items()))
    for f in m["folds"]:
        print(f"  fold {f['fold']}: val {f['val_docs']}건({f['val_groups']}그룹, 공개 {f['val_public']} · 외부 {f['val_extra']})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
