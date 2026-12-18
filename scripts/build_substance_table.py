"""조회해 둔 공공 자료(data/ref/) → 성분 분류표 app/rules/tables/substance_ghs.csv

  python3 scripts/check_ghs_coverage.py      # 먼저: 조회(API 키 필요)
  python3 scripts/build_substance_table.py   # 요청 없음

분류가 없는 CAS는 넣지 않는다("없음"은 유해성이 없다는 뜻이 아니라서 빈 행으로 두면 잘못 읽힌다).
"""
import csv
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.rules.mixture.verify import HAZARDS, category_number, hazard_keys  # noqa: E402
from app.rules.tables.loader import SUBSTANCE_CSV  # noqa: E402
from scripts.check_ghs_coverage import REF_DIR, SOURCES  # noqa: E402


def build(ref_dir=REF_DIR):
    rows = []
    for source, src in SOURCES.items():
        for path in (Path(ref_dir) / f"{source}_ghs").glob("*.json"):
            saved = json.loads(path.read_text(encoding="utf-8"))
            for text in src["read"](saved["items"])["classes"]:
                hazard, category = text.split(" : ", 1)
                # 계산하는 항목인데 구분을 못 읽으면 조용히 빠지지 않게 멈춘다
                if hazard_keys(hazard) & (set(HAZARDS) | {"sens?"}) and category_number(category) is None:
                    raise SystemExit(f"구분을 읽지 못함: {source} {saved['cas']} {text}")
                rows.append((saved["cas"], source, hazard, category, saved["fetched_at"][:10]))
    return sorted(rows, key=lambda r: ([int(x) for x in r[0].split("-")], *r[1:]))


def main():
    rows = build()
    if not rows:
        print(f"조회 결과가 없다({REF_DIR}). scripts/check_ghs_coverage.py 먼저")
        return 2
    with open(SUBSTANCE_CSV, "w", encoding="utf-8", newline="") as f:
        w = csv.writer(f, lineterminator="\n")
        w.writerow(["cas", "source", "hazard", "category", "fetched_at"])
        w.writerows(rows)
    print(f"{len({r[0] for r in rows})}개 CAS · {len(rows)}행 → {SUBSTANCE_CSV.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
