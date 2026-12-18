"""2항 분류 검증(app/rules/mixture/)을 train · val 정답과 교차검증 출력에 돌려, 무엇이 얼마나 표시되는지 잰다.

  python3 eval/cv.py report --repair v1   # 먼저: cv/pooled/ 만들기
  python3 eval/mixture_eval.py            # → report/mixture_check.csv · report/mixture_check.md

- 대상은 data/splits.csv의 train · val 혼합물(정답 성분 2건 이상)뿐이다. test · 새 test · 확인용 문서는 읽지 않는다.
- gold: 정답 라벨. 여기서 붙는 표시는 모델 오류가 아니라 문서와 성분 자료의 차이다(바닥값).
- 나머지: 교차검증 출력에 출력 보정 v1을 한 것(서빙과 같은 입력). 다른 칸의 형식 오류로 스키마를 어긴 출력도
  서빙처럼 계산하고, 계산할 수 없는 출력(JSON 파싱 실패 등)은 분모에서 빼지 않고 따로 센다.
- 분류 오류: 문서 × 항목에서 모델의 구분이 정답의 구분과 다름. 표시: 결과가 DOC_WEAKER · DOC_STRONGER.
"""
import csv
import json
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.rules.engine import run_rules  # noqa: E402
from app.rules.mixture.verify import BORDERLINE, DOC_STRONGER, DOC_WEAKER, HAZARDS, INSUFFICIENT, MATCH, MISMATCH, mixture_check, verify  # noqa: E402
from core.repair import repair_output  # noqa: E402
from core.schema import check_schema, extract_json  # noqa: E402
from eval import cv  # noqa: E402

RESULTS = (MATCH, BORDERLINE, INSUFFICIENT, DOC_WEAKER, DOC_STRONGER)
TITLES = [title for title, _, _ in HAZARDS.values()]
FAILED, SINGLE = "계산 불가", "성분 1개 이하로 추출"
FIELDS = ["condition", "doc_id", "split", "hazard", "gold", "document", "calc_min", "calc_max", "result", "review_status", "unknown_ingredients"]


def rows_of(condition, doc_id, split, label, gold, text):
    """문서 1건 → 항목별 행. label이 None이면 JSON 파싱 실패."""
    base = {"condition": condition, "doc_id": doc_id, "split": split}
    out = mixture_check(label) if label is not None else None
    if out and (out["reason"] or "").startswith("계산 실패"):
        out = None
    status = run_rules(label, text, doc_id)["review_status"] if label is not None and check_schema(label)[0] else "SCHEMA_ERROR"
    if out is None or not out["applicable"]:
        return [{**base, "hazard": t, "gold": gold[t], "document": None, "calc_min": None, "calc_max": None,
                 "result": FAILED if out is None else SINGLE, "review_status": status, "unknown_ingredients": None} for t in TITLES]
    return [{**base, **{k: i[k] for k in ("hazard", "document", "calc_min", "calc_max", "result")}, "gold": gold[i["hazard"]],
             "review_status": status, "unknown_ingredients": len(out["unknown_ingredients"])} for i in out["items"]]


def collect():
    with open(ROOT / "data/splits.csv", encoding="utf-8-sig", newline="") as f:
        split = {r["doc_id"]: r["split"] for r in csv.DictReader(f) if r["split"] in ("train", "val")}
    rows, gold, texts, skipped = [], {}, {}, []
    for d in sorted(split):
        label = json.loads((cv.LABEL_DIR / f"{d}.json").read_text(encoding="utf-8"))
        if len(label["ingredients"]) < 2:
            continue
        texts[d] = (cv.TEXT_DIR / f"{d}.txt").read_text(encoding="utf-8")
        gold[d] = {i["hazard"]: i["document"] for i in verify(label)["items"]}
        rows += rows_of("gold", d, split[d], label, gold[d], texts[d])
    for name, c in cv.load_experiments(str(cv.EXPERIMENTS))["conditions"].items():
        pred_dir = ROOT / "cv" / "pooled" / name / cv.INFER_CONDITION[c["type"]] / "val"
        missing = [d for d in gold if not (pred_dir / f"{d}.json").exists()]
        if missing:  # 일부 fold만 돌린 조건은 같은 문서로 비교할 수 없다
            skipped.append(f"{name}(대상 {len(gold)}건 중 {len(missing)}건의 출력이 없음)")
            continue
        for d in gold:
            obj = extract_json((pred_dir / f"{d}.json").read_text(encoding="utf-8"))[0]
            obj = repair_output(obj, texts[d])[0]
            rows += rows_of(name, d, split[d], obj, gold[d], texts[d])
    return rows, skipped


def docs(rows):
    return sorted({r["doc_id"] for r in rows})


def summary(rows):
    """한 조건의 행 → 표에 쓸 수."""
    flagged = [r for r in rows if r["result"] in MISMATCH]
    wrong = [r for r in rows if r["document"] != r["gold"] and r["result"] != FAILED]
    return {"n": len(docs(rows)), "results": Counter(r["result"] for r in rows), "flagged": flagged, "wrong": wrong,
            "caught": [r for r in wrong if r["result"] in MISMATCH], "right_flagged": [r for r in flagged if r["document"] == r["gold"]],
            "silent": [r for r in wrong if r["review_status"] == "OK"]}


def write_md(path, rows, skipped):
    conds = list(dict.fromkeys(r["condition"] for r in rows))
    by = {c: summary([r for r in rows if r["condition"] == c]) for c in conds}
    gold_rows = [r for r in rows if r["condition"] == "gold"]
    written = [r for r in gold_rows if r["document"]]
    L = ["# 2항 분류 검증 평가 (train · val 혼합물)", "",
         f"- 대상: 혼합물 {by['gold']['n']}건 × {len(TITLES)}항목({' · '.join(TITLES)}). 모델 출력은 교차검증 출력 + 출력 보정 v1.",
         "- **읽는 법:** 이 문서들을 보고 검증할 항목을 골랐으므로 수치가 낙관적이다. 처음 보는 문서에서의 성능이 아니다.",
         "- gold 행의 표시는 문서와 성분 자료의 차이에서 온다. 문서가 틀렸다는 뜻이 아니다(혼합물 시험 자료가 있으면 계산보다 우선한다).",
         *([f"- 제외한 조건: {', '.join(skipped)}"] if skipped else []),
         "- 생성: `python3 eval/mixture_eval.py`", "",
         "## 결과 분포 (문서 × 항목)", "",
         "| 조건 | 일치 | 경계 | 근거 부족 | 문서가 약함 | 문서가 강함 | 계산 불가 · 성분 1개 이하 | 표시가 붙은 문서 |", "|---|---|---|---|---|---|---|---|"]
    for c, s in by.items():
        L.append(f"| {c} | " + " | ".join(str(s["results"][r]) for r in RESULTS)
                 + f" | {s['results'][FAILED] + s['results'][SINGLE]} | {len(docs(s['flagged']))}/{s['n']} |")
    L += ["", "## 정답 라벨: 2항에 적힌 분류를 계산이 뒷받침하는가", "",
          "뒷받침 = 함유량을 가장 낮게 잡아도 그 항목의 분류가 나옴(구분 번호까지 같다는 뜻은 아님). 성분을 맞게 읽고 이 분류만 빠뜨린 출력이라면 표시되는 비율과 같다.", "", "| 항목 | 적힌 분류 | 뒷받침 | 표시 |", "|---|---|---|---|"]
    for t in [*TITLES, "합계"]:
        w = [r for r in written if t in (r["hazard"], "합계")]
        L.append(f"| {t} | {len(w)} | {sum(r['calc_min'] is not None for r in w)} | "
                 f"{sum(r['result'] in MISMATCH for r in gold_rows if t in (r['hazard'], '합계'))} |")
    L += ["", "## 모델 출력: 분류 오류를 잡는가 (문서 × 항목)", "",
          "계산 불가 = 출력을 읽지 못해 맞고 틀림을 따질 수 없는 문서. 기존 검사가 놓친 오류 = 그 문서의 review_status가 OK인 분류 오류. 괄호 안은 그중 이 검증이 표시한 수", "",
          "| 조건 | 계산 불가 문서 | 분류 오류 | 표시한 오류 | 기존 검사가 놓친 오류 | 맞는 분류에 붙은 표시 |", "|---|---|---|---|---|---|"]
    for c, s in by.items():
        if c != "gold":
            L.append(f"| {c} | {len(docs([r for r in rows if r['condition'] == c and r['result'] == FAILED]))} | {len(s['wrong'])} | {len(s['caught'])} | {len(s['silent'])} ({sum(r['result'] in MISMATCH for r in s['silent'])}) | {len(s['right_flagged'])} |")
    L += ["", "## 정답 라벨에 붙은 표시", "", "| 문서 | 항목 | 2항 | 계산 |", "|---|---|---|---|"]
    for r in by["gold"]["flagged"]:
        lo, hi = r["calc_min"] or "분류 안 됨", r["calc_max"] or "분류 안 됨"
        L.append(f"| {r['doc_id']} | {r['hazard']} | {r['document'] or '없음'} | {lo if lo == hi else f'{lo} ~ {hi}'} |")
    path.write_text("\n".join(L) + "\n", encoding="utf-8")


def main():
    rows, skipped = collect()
    cv.write_csv(ROOT / "report" / "mixture_check.csv", rows, FIELDS)
    write_md(ROOT / "report" / "mixture_check.md", rows, skipped)
    print((ROOT / "report" / "mixture_check.md").read_text(encoding="utf-8"))


if __name__ == "__main__":
    main()
