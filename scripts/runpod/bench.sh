#!/usr/bin/env bash
# 추출 서버를 큐를 넣기 전 · 후로 같은 pod에서 이어서 잰다(scripts/bench_extract.py). 학습 · 채점은 하지 않는다.
#
#   bash scripts/runpod/bench.sh [변경 전 커밋] [변경 후 커밋]     # 기본값: f363dbb(큐 이전, 추론 코드는 같음) · HEAD
#
# 준비물(자세한 순서는 scripts/runpod/README.md "추출 서버 측정"):
#   $WS/val_pdfs/{doc_id}.pdf      val 원본 PDF 10건만. 다른 PDF가 있으면 시작하지 않는다
#   $REPO_DIR/runs/0928_r1/adapter 어댑터(eval/experiment.json과 해시가 다르면 서버가 올리지 않는다)
# 결과: $WS/bench_<시각>/ 와 같은 이름의 .tar.gz(로그 · DB · 업로드 PDF는 넣지 않는다)
set -euo pipefail
source "$(dirname "$0")/env.sh"
cd "$(dirname "$0")/../.."
REPO=$PWD
BEFORE=$(git rev-parse --verify "${1:-f363dbb}^{commit}")
AFTER=$(git rev-parse --verify "${2:-HEAD}^{commit}")
PDFS=${PDFS:-$WS/val_pdfs}
RUNS=${RUNS:-3}
REDIS_PORT=${REDIS_PORT:-6390}
OUT=$WS/bench_$(date +%m%d_%H%M%S)
ADAPTER=$(python3 -c 'import json; print(json.load(open("eval/experiment.json"))["adapter"])')

log "1/6 준비물 확인(변경 전 ${BEFORE:0:7} · 변경 후 ${AFTER:0:7})"
[ -d "$PDFS" ] || { echo "[거부] val PDF 폴더가 없다: $PDFS"; exit 1; }
[ -d "$ADAPTER" ] || { echo "[거부] 어댑터가 없다: $REPO/$ADAPTER"; exit 1; }
git merge-base --is-ancestor "$BEFORE" "$AFTER" || { echo "[거부] 변경 전 커밋이 변경 후 커밋보다 앞서지 않는다"; exit 1; }
nvidia-smi --query-gpu=name,memory.total,driver_version --format=csv
gpu_idle_or_die

log "2/6 venv ($VENV)"
if [ ! -x "$VENV/bin/python" ]; then
  if command -v python3.12 >/dev/null; then
    python3.12 -m venv "$VENV"
  else   # 이미지에 3.12가 없으면 uv로 받는다
    python3 -m pip install -q uv
    python3 -m uv venv --seed --python 3.12 "$VENV"
  fi
  "$VENV/bin/pip" install -q torch==2.14.0 --index-url https://download.pytorch.org/whl/cu130   # setup.sh와 같은 버전
fi
source "$VENV/bin/activate"
[ -n "${SKIP_INSTALL:-}" ] || pip install -q -r requirements.txt

log "3/6 모델 스냅샷"
[ -n "${SKIP_INSTALL:-}" ] || python - <<'EOF'
import yaml
from huggingface_hub import snapshot_download
cfg = yaml.safe_load(open("pipeline/configs/r1.yaml", encoding="utf-8"))
print(snapshot_download(cfg["model"], revision=cfg["model_revision"]))
EOF

log "4/6 Redis(이 컴퓨터에서만 접속, 포트 $REDIS_PORT)"
command -v redis-server >/dev/null || { apt-get update -qq && apt-get install -y -qq redis-server >/dev/null; }
mkdir -p "$OUT"
redis-server --bind 127.0.0.1 --port "$REDIS_PORT" --save "" --dir "$OUT" > "$OUT/redis.log" 2>&1 &
REDIS_PID=$!
cleanup() {
  kill "$REDIS_PID" 2>/dev/null || true
  for side in before after; do
    git -C "$REPO" worktree remove --force "$OUT/code_$side" 2>/dev/null || true
  done
}
trap cleanup EXIT
export MSDS_REDIS_URL=redis://127.0.0.1:$REDIS_PORT/0
for _ in $(seq 50); do redis-cli -p "$REDIS_PORT" ping >/dev/null 2>&1 && break; sleep 0.1; done
kill -0 "$REDIS_PID" 2>/dev/null || { echo "[거부] Redis를 켜지 못했다:"; tail -3 "$OUT/redis.log"; exit 1; }

log "5/6 측정(반복 $RUNS회) → $OUT"
for side in before after; do
  if [ "$side" = before ]; then commit=$BEFORE; else commit=$AFTER; fi
  git worktree add -q --detach "$OUT/code_$side" "$commit"
  mkdir -p "$(dirname "$OUT/code_$side/$ADAPTER")"
  cp -R "$ADAPTER" "$OUT/code_$side/$ADAPTER"
  # shellcheck disable=SC2086  # BENCH_ARGS는 여러 인자로 나뉘어야 한다
  python scripts/bench_extract.py run --repo "$OUT/code_$side" --label "$side" --pdfs "$PDFS" --out "$OUT" --runs "$RUNS" ${BENCH_ARGS:-}
done

log "6/6 비교"
python scripts/bench_extract.py compare --out "$OUT"
tar czf "$OUT.tar.gz" -C "$WS" --exclude='code_*' --exclude=db --exclude='*.log' "$(basename "$OUT")"
log "끝 → $OUT.tar.gz (받은 뒤 pod를 삭제한다)"
