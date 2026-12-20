"""[양세윤] Case A 95건 5-fold CV 집계 · 짝 비교 보고서 생성기(문서 ID · 제조사명 없는 집계만 출력).

  python3 eval/cv95_report.py \
      --data-root /workspace/case_a_data \
      --outputs-root /workspace/case_a_outputs \
      --out-dir /workspace/cv95_report \
      --conditions base_fs,r4_bf16,r4_bf16_guided \
      --repair v2

출력(공개 저장소에 커밋 가능 — 문서 ID · 파일명 · 제조사명 없음):
  <out_dir>/scores.csv   조건 × subset(all · 서식별 · public/extra) × 지표
  <out_dir>/paired.csv   조건 쌍 짝 비교(제조사 그룹 부트스트랩 10,000회, seed 42)
  <out_dir>/report.md    요약표 · 사전 등록 판정
"""
from __future__ import annotations

import argparse
import csv
import json
import sys
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core.repair import REPAIRS  # noqa: E402
from eval.paired import FIELDS, compare, doc_outcomes  # noqa: E402
from eval.score import score_docs  # noqa: E402

GUARD_FIELDS = ("parse_rate", "schema_rate", "product_name_acc", "cas_f1", "pair_f1")
KEY_METRICS = (
    "n_docs", "parse_rate", "schema_rate", "product_name_acc", "signal_word_acc",
    "ghs_f1", "hcode_f1", "cas_f1", "pair_f1", "nocas_f1",
    "doc_exact_rate", "doc_exact_ext_rate", "fab_any_docs", "misplace_ke_n",
    "input_tokens_mean", "gen_time_mean_s",
)


def read_csv(path: Path) -> list[dict[str, str]]:
    with open(path, encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def pool_condition_outputs(outputs_root: Path, cond: str, folds: list[dict[str, str]], pool_dir: Path) -> Path:
    """fold0..k-1의 추론 출력을 조건별 pooled 폴더에 모은다."""
    target = pool_dir / cond
    target.mkdir(parents=True, exist_ok=True)
    log_rows = []
    for row in folds:
        d, f = row["doc_id"], row["fold"]
        src = outputs_root / cond / f"fold{f}" / f"{d}.json"
        if not src.is_file():
            raise FileNotFoundError(f"추론 출력 없음: {src}")
        (target / f"{d}.json").write_bytes(src.read_bytes())
    for fold_num in sorted({int(r["fold"]) for r in folds}):
        log_path = outputs_root / cond / f"fold{fold_num}" / "_log.jsonl"
        if log_path.is_file():
            log_rows.extend(log_path.read_text(encoding="utf-8").splitlines())
    if log_rows:
        (target / "_log.jsonl").write_text("\n".join(log_rows) + "\n", encoding="utf-8")
    return target


def judge_pair(pair_res: dict, a_metrics: dict, b_metrics: dict) -> tuple[str, list[str]]:
    reasons = []
    if pair_res["ci_low"] is None or pair_res["ci_low"] <= 0:
        reasons.append("구간 하한이 0 이하")
    for m in GUARD_FIELDS:
        va, vb = a_metrics.get(m), b_metrics.get(m)
        if va is not None and vb is not None and va < vb:
            reasons.append(f"{m} 하락({vb:.3f}→{va:.3f})")
    if not reasons:
        return "개선 확인", []
    return "개선을 확인하지 못했다", reasons


def generate_report(
    data_root: Path,
    outputs_root: Path,
    out_dir: Path,
    conditions: list[str],
    *,
    baseline: str = "base_fs",
    repair: str | None = None,
    n_boot: int = 10000,
    seed: int = 42,
    title: str = "Case A 95건 5-fold CV 결과",
) -> dict:
    if repair and repair not in REPAIRS:
        raise ValueError(f"알 수 없는 보정 버전: {repair}")
    folds = read_csv(data_root / "folds.csv")
    doc_ids = sorted(r["doc_id"] for r in folds)
    forms = {r["doc_id"]: r["form"] for r in folds}
    groups = {r["doc_id"]: r["split_group"] for r in folds}
    sources = {r["doc_id"]: r["source"] for r in folds}
    text_dir = data_root / "all" / "text"
    label_dir = data_root / "all" / "labels"

    out_dir.mkdir(parents=True, exist_ok=True)
    pool_root = out_dir / "_pooled"

    scores_rows = []
    metrics_by_cond: dict[str, dict[str, dict]] = {}
    outcomes_by_cond: dict[str, dict[str, dict]] = {}

    subsets = [("all", doc_ids)]
    for form in sorted(set(forms.values())):
        subsets.append((f"form:{form}", [d for d in doc_ids if forms[d] == form]))
    for src in ("public", "extra"):
        sub_ids = [d for d in doc_ids if sources[d] == src]
        if sub_ids:
            subsets.append((f"source:{src}", sub_ids))

    for cond in conditions:
        pooled = pool_condition_outputs(outputs_root, cond, folds, pool_root)
        accs_all, _, details = score_docs(
            doc_ids, {d: "all" for d in doc_ids}, label_dir, pooled, text_dir, quiet=True, repair=repair
        )
        outcomes_by_cond[cond] = {d: doc_outcomes(det) for d, det in details.items()}
        metrics_by_cond[cond] = {"all": dict(accs_all["all"].rows())}
        accs_form, _, _ = score_docs(doc_ids, forms, label_dir, pooled, text_dir, quiet=True, repair=repair)
        for form, acc in accs_form.items():
            metrics_by_cond[cond][f"form:{form}"] = dict(acc.rows())
        accs_src, _, _ = score_docs(doc_ids, sources, label_dir, pooled, text_dir, quiet=True, repair=repair)
        for src, acc in accs_src.items():
            metrics_by_cond[cond][f"source:{src}"] = dict(acc.rows())

        for sub_name, _ in subsets:
            agg = metrics_by_cond[cond].get(sub_name) or {}
            for k in KEY_METRICS:
                if k in agg and agg[k] is not None:
                    v = agg[k]
                    scores_rows.append({"condition": cond, "subset": sub_name, "metric": k,
                                        "value": f"{v:.6f}" if isinstance(v, float) else str(v)})

    with open(out_dir / "scores.csv", "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=("condition", "subset", "metric", "value"), lineterminator="\n")
        w.writeheader()
        w.writerows(scores_rows)

    paired_rows = []
    pairs = [(c, baseline) for c in conditions if c != baseline]
    if "r4_bf16_guided" in conditions and "r4_bf16" in conditions:
        pairs.append(("r4_bf16_guided", "r4_bf16"))

    verdicts = {}
    keep_fields = {"doc_exact_ext", "schema_rate", "ghs_classification", "hazard_statements", "cas", "pair", "nocas"}
    for a, b in pairs:
        for res in compare(outcomes_by_cond[a], outcomes_by_cond[b], groups, doc_ids, n_boot=n_boot, seed=seed):
            field = res["metric"]
            if field not in keep_fields:
                continue
            lo = "" if res["ci_low"] is None else f"{res['ci_low']:.6f}"
            hi = "" if res["ci_high"] is None else f"{res['ci_high']:.6f}"
            paired_rows.append({
                "a": a, "b": b, "field": field,
                "n_docs": res["n_docs"], "n_groups": res["n_groups"],
                "wins": res["win"], "losses": res["loss"], "ties": res["tie"],
                "diff": f"{res['mean_diff']:.6f}", "ci_low": lo, "ci_high": hi,
            })
            if field == "doc_exact_ext":
                verdict, reasons = judge_pair(res, metrics_by_cond[a]["all"], metrics_by_cond[b]["all"])
                verdicts[f"{a} vs {b}"] = {"res": res, "verdict": verdict, "reasons": reasons}

    with open(out_dir / "paired.csv", "w", encoding="utf-8", newline="") as f:
        cols = ("a", "b", "field", "n_docs", "n_groups", "wins", "losses", "ties", "diff", "ci_low", "ci_high")
        w = csv.DictWriter(f, fieldnames=cols, lineterminator="\n")
        w.writeheader()
        w.writerows(paired_rows)

    form_counts = Counter(forms.values())
    lines = [
        f"# {title}{f' (출력 보정 {repair})' if repair else ''}",
        "",
        f"- 문서 {len(doc_ids)}건 · 제조사 그룹 {len(set(groups.values()))}개 · 서식별 "
        + " · ".join(f"{k} {v}" for k, v in sorted(form_counts.items())),
        f"- 주지표 `doc_exact_ext`, 제조사 그룹 부트스트랩 {n_boot}회(seed {seed}) 95% 구간",
        f"- 생성 시각: {datetime.now(timezone.utc).isoformat(timespec='seconds')} (문서 ID · 제조사명 없는 집계)",
        "",
        "## 주 판정 (doc_exact_ext)",
        "",
    ]
    for label, info in verdicts.items():
        r = info["res"]
        reason_txt = f" (사유: {', '.join(info['reasons'])})" if info["reasons"] else ""
        ci_txt = f"[{r['ci_low']:+.3f}, {r['ci_high']:+.3f}]" if r["ci_low"] is not None else "[구간 불가]"
        lines.append(
            f"- **{label}**: {r['mean_diff']:+.3f} `{ci_txt}` "
            f"(승 {r['win']} · 패 {r['loss']} · 무 {r['tie']}) → **{info['verdict']}**{reason_txt}"
        )

    for sub_name, sub_ids in subsets:
        lines += ["", f"## 지표 — {sub_name} ({len(sub_ids)}건)", ""]
        lines.append("| 지표 | " + " | ".join(conditions) + " |")
        lines.append("|---|" + "|".join("---" for _ in conditions) + "|")
        for m in KEY_METRICS:
            vals = []
            for c in conditions:
                v = metrics_by_cond[c][sub_name].get(m)
                vals.append("—" if v is None else (f"{v:.3f}" if isinstance(v, float) else str(v)))
            lines.append(f"| {m} | " + " | ".join(vals) + " |")

    (out_dir / "report.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return {"n_docs": len(doc_ids), "n_groups": len(set(groups.values())), "verdicts": {k: v["verdict"] for k, v in verdicts.items()}}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--data-root", type=Path, required=True)
    ap.add_argument("--outputs-root", type=Path, required=True)
    ap.add_argument("--out-dir", type=Path, required=True)
    ap.add_argument("--conditions", default="base_fs,r4_bf16,r4_bf16_guided")
    ap.add_argument("--baseline", default="base_fs")
    ap.add_argument("--repair", choices=sorted(REPAIRS))
    ap.add_argument("--n-boot", type=int, default=10000)
    ap.add_argument("--seed", type=int, default=42)
    ap.add_argument("--title", default="Case A 95건 5-fold CV 결과")
    args = ap.parse_args(argv)

    conds = [c.strip() for c in args.conditions.split(",") if c.strip()]
    summary = generate_report(
        args.data_root, args.outputs_root, args.out_dir, conds,
        baseline=args.baseline, repair=args.repair, n_boot=args.n_boot, seed=args.seed, title=args.title,
    )
    print(f"집계 완료({summary['n_docs']}건 · {summary['n_groups']}그룹) → {args.out_dir / 'report.md'}")
    for k, v in summary["verdicts"].items():
        print(f"  {k}: {v}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
