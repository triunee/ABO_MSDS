"""[양세윤] 순수 bf16 LoRA 어댑터를 bf16 베이스 모델에 병합(merge_and_unload)해 단일 HF 폴더로 저장한다.

  python3 pipeline/merge_bf16.py --adapter /workspace/runs/r4_bf16/adapter --out /workspace/merged/r4_bf16
  python3 pipeline/merge_bf16.py --adapter ... --out ... --device cuda   # 24GB+ GPU(RTX 4090)에서 빠르게 병합

설계:
- 4bit NF4 위에서 학습한 어댑터(quantization=nf4)를 bf16 원본에 그대로 병합하면 가중치 격자가 어긋난다
  (report/deploy/merged_nf4_val.md). 같은 run 폴더의 config.json에 quantization != "none"이면 기본으로 거부한다.
- 출력 폴더에는 병합 가중치 · 토크나이저 · merge_meta.json(베이스 리비전 · 어댑터 해시 · 병합 파일 해시)을 남긴다.
- 가중치가 저장소에 커밋되지 않도록 출력 경로가 runs/ 밖의 저장소 내부이면 거부한다.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from eval.infer import sha256_dir  # noqa: E402
from eval.seal import outside_repo  # noqa: E402

BASE_CONFIG = ROOT / "pipeline" / "configs" / "r1.yaml"


def default_base_spec() -> tuple[str, str | None]:
    cfg = yaml.safe_load(BASE_CONFIG.read_text(encoding="utf-8")) or {}
    return cfg["model"], cfg.get("model_revision")


def git_state() -> dict:
    try:
        commit = subprocess.check_output(["git", "rev-parse", "--short", "HEAD"], cwd=ROOT, text=True).strip()
        dirty = bool(subprocess.check_output(["git", "status", "--porcelain", "--untracked-files=no"], cwd=ROOT, text=True).strip())
        return {"commit": commit, "dirty": dirty}
    except Exception:
        return {"commit": None, "dirty": None}


def check_adapter_for_bf16_merge(adapter_dir: Path, force: bool = False) -> dict:
    """어댑터 폴더와 형제 config.json을 검사한다. → (run config dict 또는 {})."""
    adapter_dir = Path(adapter_dir).resolve()
    if not (adapter_dir / "adapter_config.json").is_file():
        raise ValueError(f"어댑터 폴더에 adapter_config.json이 없습니다: {adapter_dir}")
    run_cfg_path = adapter_dir.parent / "config.json"
    if not run_cfg_path.is_file():
        return {}
    run_meta = json.loads(run_cfg_path.read_text(encoding="utf-8"))
    quant = (run_meta.get("config") or {}).get("quantization", "nf4")
    if quant != "none" and not force:
        raise ValueError(
            f"이 어댑터는 quantization={quant!r}로 학습됐습니다. 순수 bf16 병합 대상(quantization='none')이 아닙니다. "
            "그래도 병합하려면 --force를 지정하세요."
        )
    return run_meta


def check_out_dir(out_dir: Path, overwrite: bool = False) -> Path:
    """출력 경로 검사: 저장소 루트 아래(runs/ 제외) 금지, 비어 있지 않으면 --overwrite 필요."""
    out = Path(out_dir).resolve()
    runs_dir = (ROOT / "runs").resolve()
    in_runs = out == runs_dir or runs_dir in out.parents
    if not outside_repo(out) and not in_runs:
        raise ValueError(f"병합 모델 가중치는 저장소 밖이나 runs/ 아래에만 저장합니다: {out}")
    if out.exists() and any(out.iterdir()) and not overwrite:
        raise ValueError(f"출력 폴더가 이미 존재하고 비어 있지 않습니다: {out} (--overwrite로 덮어쓰기)")
    return out


def hash_merged_weights(out_dir: Path) -> dict[str, str]:
    """병합 폴더의 safetensors · config 파일별 sha256."""
    hashes = {}
    for p in sorted(out_dir.iterdir()):
        if p.is_file() and (p.suffix == ".safetensors" or p.name in ("config.json", "generation_config.json")):
            h = hashlib.sha256()
            with open(p, "rb") as f:
                for chunk in iter(lambda: f.read(1 << 20), b""):
                    h.update(chunk)
            hashes[p.name] = h.hexdigest()
    return hashes


def build_merge_meta(
    base_model: str,
    base_revision: str | None,
    model_commit: str | None,
    adapter_dir: Path,
    adapter_sha256: str,
    run_meta: dict,
    merged_hashes: dict[str, str],
) -> dict:
    return {
        "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "merge_mode": "bf16",
        "git": git_state(),
        "base_model": base_model,
        "base_revision": base_revision,
        "model_commit": model_commit,
        "adapter_name": run_meta.get("name"),
        "adapter_sha256": adapter_sha256,
        "prompt": ((run_meta.get("augmentation") or {}).get("prompt")),
        "quantization": (run_meta.get("config") or {}).get("quantization", "unknown"),
        "merged_files_sha256": merged_hashes,
    }


def merge(
    adapter_dir: Path,
    out_dir: Path,
    base_model: str | None = None,
    base_revision: str | None = None,
    device: str = "cpu",
    overwrite: bool = False,
    force: bool = False,
) -> dict:
    import torch
    from peft import PeftModel
    from transformers import AutoModelForCausalLM, AutoTokenizer

    run_meta = check_adapter_for_bf16_merge(adapter_dir, force=force)
    out = check_out_dir(out_dir, overwrite=overwrite)
    default_model, default_rev = default_base_spec()
    model_name = base_model or (run_meta.get("config") or {}).get("model") or default_model
    revision = base_revision if base_revision is not None else (run_meta.get("config") or {}).get("model_revision", default_rev)

    adapter_sha = sha256_dir(adapter_dir)
    if out.exists() and overwrite:
        shutil.rmtree(out)
    out.mkdir(parents=True, exist_ok=True)

    device_map = {"": 0} if device == "cuda" else "cpu"
    tok = AutoTokenizer.from_pretrained(model_name, revision=revision)
    base = AutoModelForCausalLM.from_pretrained(model_name, revision=revision, dtype=torch.bfloat16, device_map=device_map)
    commit = getattr(base.config, "_commit_hash", None)
    if revision and commit and commit != revision:
        raise RuntimeError(f"베이스 리비전 불일치: 기대 {revision}, 실제 {commit}")

    peft_model = PeftModel.from_pretrained(base, str(adapter_dir))
    merged = peft_model.merge_and_unload()
    merged.save_pretrained(out, safe_serialization=True)
    tok.save_pretrained(out)

    meta = build_merge_meta(model_name, revision, commit, Path(adapter_dir), adapter_sha, run_meta, hash_merged_weights(out))
    (out / "merge_meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return meta


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--adapter", type=Path, required=True, help="bf16 LoRA 어댑터 폴더")
    ap.add_argument("--out", type=Path, required=True, help="병합 모델 저장 폴더(저장소 밖 또는 runs/ 아래)")
    ap.add_argument("--base", help="베이스 모델 이름(기본: run config.json 또는 r1.yaml)")
    ap.add_argument("--revision", help="베이스 HF 리비전(기본: run config.json 또는 r1.yaml)")
    ap.add_argument("--device", choices=("cpu", "cuda"), default="cpu", help="병합 장치(기본 cpu, 24GB+ GPU면 cuda)")
    ap.add_argument("--overwrite", action="store_true", help="기존 출력 폴더를 지우고 다시 씀")
    ap.add_argument("--force", action="store_true", help="quantization != none 어댑터도 강제 병합")
    args = ap.parse_args(argv)

    try:
        meta = merge(args.adapter, args.out, args.base, args.revision, args.device, args.overwrite, args.force)
    except (ValueError, RuntimeError) as issue:
        print(f"[거부] {issue}", file=sys.stderr)
        return 1
    print(f"병합 완료 → {args.out} (adapter_sha256={meta['adapter_sha256'][:12]}…, files={len(meta['merged_files_sha256'])})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
