#!/usr/bin/env bash
# Compose로 켠 서버의 DB와 파일(업로드 PDF · 근거)을 함께 백업하고 복원한다. 저장소 루트에서 실행한다.
#   scripts/compose_backup.sh save    data/db/backup/2026-12-19    # 켜진 상태에서 해도 된다
#   scripts/compose_backup.sh restore data/db/backup/2026-12-19    # 비어 있는 서버에만 된다
# 둘은 문서 번호로 이어져 있어 한쪽만 되돌리면 다른 문서의 근거가 보일 수 있다.
set -euo pipefail
[[ $# == 2 && ( $1 == save || $1 == restore ) ]] || { echo "쓰는 법: $0 save|restore 폴더" >&2; exit 2; }
dir=$2
sql() { docker compose exec -T postgres sh -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -v ON_ERROR_STOP=1 -Atc "$1"' sh "$1"; }

if [[ $1 == save ]]; then
  if [[ -e $dir ]]; then echo "[거부] 이미 있는 폴더입니다: $dir" >&2; exit 1; fi
  mkdir -p "$dir.tmp"
  # DB를 먼저 뜬다. 파일은 커밋하기 전에 쓰므로, 나중에 뜬 파일에는 DB에 있는 문서의 파일이 모두 들어 있다
  docker compose exec -T postgres sh -c 'pg_dump -U "$POSTGRES_USER" -Fc "$POSTGRES_DB"' > "$dir.tmp/db.dump"
  docker compose exec -T api tar -C /data --exclude='.tmp-*' -cf - . > "$dir.tmp/files.tar"
  mv "$dir.tmp" "$dir"  # 끝까지 된 것만 최종 이름으로 남긴다
  echo "백업했습니다: $dir"
  exit
fi

[[ -s $dir/db.dump && -s $dir/files.tar ]] || { echo "[거부] db.dump와 files.tar가 있어야 합니다: $dir" >&2; exit 1; }
docker compose stop web api worker
docker compose up -d --wait postgres
tables=$(sql "SELECT COUNT(*) FROM pg_tables WHERE schemaname = 'public'")
rows=0
if (( tables > 0 )); then rows=$(sql "SELECT (SELECT COUNT(*) FROM msds_documents) + (SELECT COUNT(*) FROM extraction_jobs)"); fi
files=$(docker compose run --rm -T --no-deps api sh -c 'find /data -type f | wc -l')
if (( rows > 0 || files > 0 )); then
  echo "[거부] 이미 데이터가 있습니다(DB ${rows}행, 파일 ${files}개). 아무것도 바꾸지 않았습니다. 'docker compose up -d'로 다시 켜세요." >&2
  exit 1
fi
docker compose exec -T postgres sh -c 'pg_restore -U "$POSTGRES_USER" -d "$POSTGRES_DB" --clean --if-exists --single-transaction' < "$dir/db.dump"
docker compose run --rm -T --no-deps api tar -C /data -xf - < "$dir/files.tar"
docker compose up -d --wait
echo "복원했습니다: $dir"
