"""[양세윤] 실행 중인 vLLM 서버(OpenAI 호환 API)로 평가셋 문서를 병렬 추론해 eval/infer.py와 같은 형식으로 저장한다.

  python3 eval/infer_vllm.py \
      --vllm-url http://127.0.0.1:8001/v1 --model r4_bf16 \
      --splits /workspace/case_a/fold0/splits.csv --split val \
      --text-dir /workspace/case_a/all/text --label-dir /workspace/case_a/all/labels \
      --out-dir /workspace/case_a/outputs/r4_bf16/fold0 --workers 4 [--guided]

출력:
  <out_dir>/{doc_id}.json   모델 원본 출력 문자열(파싱 실패도 원문 그대로)
  <out_dir>/_log.jsonl      문서별 시간 · 토큰 · 한도 도달 여부
  <out_dir>/_run.jsonl      프롬프트 버전 · 해시 · 입력 해시(eval/score.py 호환)
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import sys
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core.prompt import CHAT_TEMPLATE_KWARGS, DEFAULT_PROMPT, PROMPTS, build_messages, prompt_sha256  # noqa: E402
from src.schema import MSDSLabel  # noqa: E402


def read_splits(path: Path) -> dict[str, dict[str, str]]:
    with open(path, encoding="utf-8-sig", newline="") as f:
        return {r["doc_id"]: r for r in csv.DictReader(f)}


def load_fewshot(fewshot_json: Path, text_dir: Path, label_dir: Path) -> tuple[list[str], list[tuple[str, dict]]]:
    ids = json.loads(fewshot_json.read_text(encoding="utf-8"))["fewshot_doc_ids"]
    pairs = []
    for d in ids:
        txt = (text_dir / f"{d}.txt").read_text(encoding="utf-8")
        lab = json.loads((label_dir / f"{d}.json").read_text(encoding="utf-8"))
        pairs.append((txt, lab))
    return ids, pairs


def call_vllm(
    vllm_url: str,
    model: str,
    messages: list[dict],
    max_new_tokens: int,
    guided_schema: dict | None,
    timeout: float,
) -> tuple[str, float, int | None, int | None, bool]:
    payload: dict = {
        "model": model,
        "messages": messages,
        "temperature": 0.0,
        "max_tokens": max_new_tokens,
        "chat_template_kwargs": dict(CHAT_TEMPLATE_KWARGS),
    }
    if guided_schema is not None:
        payload["response_format"] = {
            "type": "json_schema",
            "json_schema": {"name": "MSDSLabel", "schema": guided_schema},
        }
    req = urllib.request.Request(
        f"{vllm_url.rstrip('/')}/chat/completions",
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json", "Accept": "application/json"},
        method="POST",
    )
    t0 = time.perf_counter()
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as issue:
        detail = issue.read().decode("utf-8", errors="replace")[:300]
        raise RuntimeError(f"vLLM HTTP {issue.code}: {detail}") from issue
    elapsed = time.perf_counter() - t0
    choice = (body.get("choices") or [{}])[0]
    raw = (choice.get("message") or {}).get("content")
    if raw is None:
        raise RuntimeError("vLLM 응답에 message.content가 없습니다.")
    usage = body.get("usage") or {}
    in_tok, out_tok = usage.get("prompt_tokens"), usage.get("completion_tokens")
    hit = choice.get("finish_reason") == "length" or (isinstance(out_tok, int) and out_tok >= max_new_tokens)
    return raw, elapsed, in_tok, out_tok, bool(hit)


def run_infer(
    *,
    vllm_url: str,
    model: str,
    splits_csv: Path,
    split: str,
    text_dir: Path,
    label_dir: Path | None,
    out_dir: Path,
    fewshot_json: Path | None = None,
    prompt: str = DEFAULT_PROMPT,
    max_new_tokens: int = 2048,
    guided: bool = False,
    workers: int = 4,
    timeout: float = 180.0,
    limit: int | None = None,
) -> dict:
    splits = read_splits(splits_csv)
    doc_ids = sorted(d for d, r in splits.items() if r["split"] == split)
    if limit is not None:
        doc_ids = doc_ids[:limit]
    if not doc_ids:
        raise ValueError(f"splits({splits_csv})에 split={split!r} 문서가 없습니다.")

    fewshot_ids: list[str] = []
    fewshot: list[tuple[str, dict]] = []
    if fewshot_json is not None:
        if label_dir is None:
            raise ValueError("--fewshot-json을 쓰려면 --label-dir이 필요합니다.")
        fewshot_ids, fewshot = load_fewshot(fewshot_json, text_dir, label_dir)

    out_dir.mkdir(parents=True, exist_ok=True)
    h = hashlib.sha256()
    texts: dict[str, str] = {}
    for d in doc_ids:
        p = text_dir / f"{d}.txt"
        content = p.read_text(encoding="utf-8")
        texts[d] = content
        h.update(d.encode("utf-8"))
        h.update(content.encode("utf-8"))
    inputs_sha = h.hexdigest()

    schema = MSDSLabel.model_json_schema() if guided else None
    todo = [d for d in doc_ids if not (out_dir / f"{d}.json").is_file()]
    logs: list[dict] = []

    def work(doc_id: str) -> dict:
        msgs = build_messages(texts[doc_id], fewshot, prompt=prompt)
        raw, sec, n_in, n_out, hit = call_vllm(vllm_url, model, msgs, max_new_tokens, schema, timeout)
        (out_dir / f"{doc_id}.json").write_text(raw, encoding="utf-8")
        return {
            "doc_id": doc_id,
            "skipped": None,
            "gen_time_sec": round(sec, 3),
            "input_tokens": n_in,
            "output_tokens": n_out,
            "hit_max_new_tokens": hit,
            "model": model,
            "guided": guided,
            "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        }

    with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
        futs = {pool.submit(work, d): d for d in todo}
        for fut in as_completed(futs):
            logs.append(fut.result())

    if logs:
        with open(out_dir / "_log.jsonl", "a", encoding="utf-8") as f:
            for row in sorted(logs, key=lambda r: r["doc_id"]):
                f.write(json.dumps(row, ensure_ascii=False) + "\n")

    run_record = {
        "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "backend": "vllm",
        "model": model,
        "guided": guided,
        "prompt_version": prompt,
        "prompt_sha256": prompt_sha256(prompt),
        "max_new_tokens": max_new_tokens,
        "fewshot_doc_ids": fewshot_ids,
        "n_docs": len(doc_ids),
        "n_generated": len(logs),
        "inputs_sha256": inputs_sha,
    }
    with open(out_dir / "_run.jsonl", "a", encoding="utf-8") as f:
        f.write(json.dumps(run_record, ensure_ascii=False) + "\n")
    return run_record


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--vllm-url", required=True)
    ap.add_argument("--model", required=True)
    ap.add_argument("--splits", type=Path, required=True)
    ap.add_argument("--split", default="val")
    ap.add_argument("--text-dir", type=Path, required=True)
    ap.add_argument("--label-dir", type=Path)
    ap.add_argument("--out-dir", type=Path, required=True)
    ap.add_argument("--fewshot-json", type=Path)
    ap.add_argument("--prompt", choices=sorted(PROMPTS), default=DEFAULT_PROMPT)
    ap.add_argument("--max-new-tokens", type=int, default=2048)
    ap.add_argument("--guided", action="store_true")
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--timeout", type=float, default=180.0)
    ap.add_argument("--limit", type=int)
    args = ap.parse_args(argv)

    rec = run_infer(
        vllm_url=args.vllm_url, model=args.model, splits_csv=args.splits, split=args.split,
        text_dir=args.text_dir, label_dir=args.label_dir, out_dir=args.out_dir,
        fewshot_json=args.fewshot_json, prompt=args.prompt, max_new_tokens=args.max_new_tokens,
        guided=args.guided, workers=args.workers, timeout=args.timeout, limit=args.limit,
    )
    print(f"추론 완료({args.model}{'+guided' if args.guided else ''}): {rec['n_generated']}/{rec['n_docs']}건 → {args.out_dir}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
