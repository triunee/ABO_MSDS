"""train · val 정답에 나온 성분 CAS가 공개 GHS 분류 자료에서 얼마나 조회되는지 센다(2항 분류 검증이 가능한지 보는 사전 확인).

  python3 scripts/check_ghs_coverage.py --dry-run                   # 요청 없이 대상 건수만(키 필요 없음)
  python3 scripts/check_ghs_coverage.py --source kosha --limit 10   # 한 자료만 10건 조회(점검용, 보고서는 안 만듦)
  python3 scripts/check_ghs_coverage.py                             # 전체 조회 → report/ghs_coverage.csv · report/ghs_coverage.md

자료(둘 다 공공데이터포털, 이용허락범위 제한 없음. 활용신청은 따로 한다):
- keco: 한국환경공단 유독물GHS 정보 조회 서비스 https://www.data.go.kr/data/15149423/openapi.do
- kosha: 한국산업안전보건공단 물질안전보건자료 조회 서비스 https://www.data.go.kr/data/15157612/openapi.do
  CAS로 목록에서 chemId를 찾고(1번) 2항 상세를 읽는다(1번). 공단 안내상 MSDS 작성 · 검토의 참고용이다.
키: 저장소 루트 .env(git 제외)의 DATA_GO_KR_API_KEY. Encoding · Decoding 키 모두 된다.

- 대상은 data/splits.csv의 train · val 정답뿐이다. test · 새 test · 확인용 문서는 읽지 않는다. 밖으로 나가는 값은 CAS 번호와 chemId뿐이다.
- 조회한 CAS는 data/ref/{keco,kosha}_ghs/{cas}.json(git 제외)에 조회 시각과 함께 저장하고, 다시 돌리면 건너뛴다(--refresh로 다시 조회).
- 조회 실패는 "없음"으로 세지 않는다. 따로 적고 종료 코드 1로 끝낸다. 실패는 저장하지 않으므로 다시 돌리면 그 건만 조회한다.
- "없음"은 이 자료에 없다는 뜻이다. 유해성이 없다는 뜻이 아니다.
"""
import argparse
import collections
import csv
import datetime
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core.normalize import norm_cas  # noqa: E402

KECO_URL = "https://apis.data.go.kr/B552584/kecoapi/ncisghs/ghsList"
KOSHA_URL = "https://apis.data.go.kr/B552468/msdschem1"
KEY_NAME = "DATA_GO_KR_API_KEY"
REF_DIR = ROOT / "data" / "ref"
REPORT_DIR = ROOT / "report"
ROWS = 100
OK_CODES = {"0", "00", "200"}
NO_DATA_CODES = {"3", "03"}
RETRY_CODES = {"1", "01", "2", "02", "4", "04", "5", "05", "23"}  # 서버 일시 오류 · 초당 호출 초과
CAS_RE = re.compile(r"(?<!\d)\d{2,7}-\d{2}-\d(?!\d)")

FOUND, NO_CLASS, MISSING, FAILED = "분류 있음", "물질만 있음", "없음", "조회 실패"


class ApiError(Exception):
    """한 건의 조회 실패. retry면 다시 시도할 만한 오류."""

    def __init__(self, message, retry=False):
        super().__init__(message)
        self.retry = retry


class FatalApiError(ApiError):
    """키 · 권한 · 하루 한도 — 나머지도 모두 실패하므로 멈춘다."""


# ---------------------------------------------------------------- 대상 CAS
def read_key(env_file=ROOT / ".env"):
    """환경 변수가 먼저, 없으면 .env. Encoding 키(%2B 등)는 풀어서 돌려준다(요청할 때 다시 인코딩)."""
    key = os.environ.get(KEY_NAME, "")
    if not key and env_file.exists():
        for line in env_file.read_text(encoding="utf-8").splitlines():
            name, sep, value = line.partition("=")
            if sep and name.strip() == KEY_NAME:
                key = value.strip().strip('"').strip("'")
    return urllib.parse.unquote(key.strip())


def load_docs(splits_csv=ROOT / "data" / "splits.csv", label_dir=ROOT / "data" / "labels"):
    """train · val 문서 → [{doc_id, split, ingredients, has_ghs}]. 정답 파일이 없으면 FileNotFoundError."""
    with open(splits_csv, encoding="utf-8-sig", newline="") as f:
        rows = [r for r in csv.DictReader(f) if r["split"] in ("train", "val")]
    docs = []
    for r in rows:
        label = json.loads((Path(label_dir) / f"{r['doc_id']}.json").read_text(encoding="utf-8"))
        docs.append({"doc_id": r["doc_id"], "split": r["split"], "has_ghs": bool(label["ghs_classification"]),
                     "ingredients": [{"name": i["chemical_name"], "cas": norm_cas(i["cas_number"])}
                                     for i in label["ingredients"]]})
    return docs


def collect_cas(docs):
    """→ {cas: {"names": Counter, "docs": set}}, CAS 순."""
    out = {}
    for d in docs:
        for i in d["ingredients"]:
            if i["cas"]:
                e = out.setdefault(i["cas"], {"names": collections.Counter(), "docs": set()})
                e["names"][i["name"]] += 1
                e["docs"].add(d["doc_id"])
    return dict(sorted(out.items(), key=lambda kv: tuple(int(x) if x.isdigit() else 0 for x in kv[0].split("-"))))


# ---------------------------------------------------------------- 조회
def _as_list(v):
    """JSON 변환에서 흔한 모양(한 건이면 dict, 없으면 빈 문자열 · null, {"item": [...]})을 목록으로."""
    if isinstance(v, dict) and set(v) == {"item"}:
        v = v["item"]
    if not v:
        return []
    return v if isinstance(v, list) else [v]


def parse_response(body):
    """응답 본문(JSON 또는 XML) → (items, totalCount). 오류 응답이면 ApiError · FatalApiError."""
    text = body.decode("utf-8", errors="replace").strip()
    if text.startswith("<"):
        return _parse_xml(text)
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        # 본문을 오류 문구에 넣지 않는다(요청 값이 되돌아올 수 있음)
        raise ApiError(f"JSON이 아닌 응답({len(body)}바이트)") from None
    data = data.get("response", data) if isinstance(data, dict) else {}
    header, content = data.get("header") or {}, data.get("body") or {}
    code = str(header.get("resultCode", "?"))
    if code in NO_DATA_CODES:
        return [], 0
    if code not in OK_CODES:
        _raise(code, str(header.get("resultMsg", "")))
    if "items" not in content and "totalCount" not in content:
        raise ApiError("응답에 items · totalCount가 없음(응답 형식이 명세와 다름)")
    items = _as_list(content.get("items"))
    return items, int(content.get("totalCount") or len(items))


def _parse_xml(text):
    """공단 자료는 XML이다. 게이트웨이 오류는 어느 자료든 XML로 온다."""
    try:
        root = ET.fromstring(text)
    except ET.ParseError:
        raise ApiError(f"XML을 읽지 못함({len(text)}자)") from None
    code = (root.findtext(".//resultCode") or root.findtext(".//returnReasonCode") or "?").strip()
    if code in NO_DATA_CODES:
        return [], 0
    if code not in OK_CODES:
        _raise(code, (root.findtext(".//resultMsg") or root.findtext(".//errMsg") or "XML 응답").strip())
    if root.find("body") is None:
        raise ApiError("응답에 body가 없음(응답 형식이 명세와 다름)")
    items = [{c.tag: (c.text or "").strip() for c in i} for i in root.iter("item")]
    return items, int(root.findtext("body/totalCount") or len(items))


def _raise(code, msg):
    if code in RETRY_CODES:
        raise ApiError(f"오류 {code}: {msg}", retry=True)
    if code in {"20", "21", "22", "30", "31", "32", "97"}:
        raise FatalApiError(f"오류 {code}: {msg}")
    raise ApiError(f"오류 {code}: {msg}")


def request(url, params, key, timeout=20):
    try:
        with urllib.request.urlopen(f"{url}?{urllib.parse.urlencode({'serviceKey': key, **params})}", timeout=timeout) as r:
            return r.read()
    except urllib.error.HTTPError as e:
        body = e.read()
        if e.code in (401, 403):
            raise FatalApiError(f"HTTP {e.code}(키 · 활용신청 확인)") from None
        if e.code == 429 or e.code >= 500:
            raise ApiError(f"HTTP {e.code}", retry=True) from None
        if body.strip()[:1] in (b"<", b"{"):
            return body  # 오류 코드가 본문에 있다 → parse_response가 읽는다
        raise ApiError(f"HTTP {e.code}") from None
    except (urllib.error.URLError, TimeoutError, ConnectionError) as e:
        raise ApiError(f"연결 실패: {getattr(e, 'reason', e)}", retry=True) from None


def call(get, url, params, retries=3, wait=1.0):
    """get(url, params) → (items, totalCount). 일시 오류만 다시 시도한다."""
    for attempt in range(retries):
        try:
            return parse_response(get(url, params))
        except ApiError as e:
            if not e.retry or attempt == retries - 1:
                raise
            time.sleep(wait * 2 ** attempt)


def search(cas, get, url, params, wait=1.0):
    """목록 검색 → 그 CAS와 정확히 같은 물질만. 부분 일치로 딸려 온 다른 물질은 버린다."""
    matched, page, seen = [], 1, 0
    while True:
        items, total = call(get, url, {**params, "pageNo": page, "numOfRows": ROWS}, wait=wait)
        seen += len(items)
        matched += [i for i in items if cas in CAS_RE.findall(norm_cas(i.get("casNo")) or "")]
        if not items or seen >= total:
            return matched
        page += 1


# ---------------------------------------------------------------- 자료별 조회 · 해석
def _uniq(values):
    return list(dict.fromkeys(v for v in values if v and v != "-"))


def lookup_keco(cas, get, wait=1.0):
    return search(cas, get, KECO_URL, {"searchGubun": 2, "searchNm": cas, "returnType": "JSON"}, wait)


def read_keco(items):
    rows = [{k: (h.get(k) or "").strip() for k in ("hrmflnClsfArtclNm", "clsfGrd", "hrmDngrCd")}
            for i in items for h in _as_list(i.get("hrmflnList"))]
    text = lambda k: _uniq(str(i.get(k) or "").strip() for i in items)  # noqa: E731
    return {"classes": _uniq(f"{r['hrmflnClsfArtclNm']} : {r['clsfGrd']}" for r in rows if r["hrmflnClsfArtclNm"]),
            "h_codes": _uniq(r["hrmDngrCd"] for r in rows), "signal": text("sfsgwd"), "m_factor": text("mfctrCn"), "note": []}


def lookup_kosha(cas, get, wait=1.0):
    """목록에서 찾은 물질마다 2항 상세를 붙인다. 2항의 분류 칸(B02)이 없으면 "분류 없음"이 아니라 실패로 본다."""
    found = search(cas, get, f"{KOSHA_URL}/getChemList001", {"searchWrd": cas, "searchCnd": 1}, wait)
    for i in found:
        i["section2"] = call(get, f"{KOSHA_URL}/getChemDetail021", {"chemId": i["chemId"]}, wait=wait)[0]
        if not any(d.get("msdsItemCode") == "B02" for d in i["section2"]):
            raise ApiError(f"2항 상세에 분류 칸이 없음(chemId {i['chemId']})")
    return found


def read_kosha(items):
    """"인화성 액체 : 구분2|생식독성 : 구분2" → 분류 목록. "자료없음" 같은 서술은 분류가 아니라 note에 남긴다."""
    parts = lambda code: [p.strip() for i in items for d in i["section2"] if d.get("msdsItemCode") == code  # noqa: E731
                          for p in d.get("itemDetail", "").split("|") if p.strip()]
    return {"classes": _uniq(p for p in parts("B02") if " : " in p),
            "h_codes": _uniq(m.group() for p in parts("B0406") if (m := re.match(r"H\d{3}[A-Za-z]*(?:\s*\+\s*H\d{3}[A-Za-z]*)*", p))),
            "signal": _uniq(p for p in parts("B0404") if p in ("위험", "경고")),
            "m_factor": [], "note": _uniq(p for p in parts("B02") if " : " not in p)}


SOURCES = {
    "keco": {"name": "환경공단", "title": "한국환경공단 유독물GHS 정보 조회 서비스",
             "page": "https://www.data.go.kr/data/15149423/openapi.do", "url": KECO_URL, "lookup": lookup_keco, "read": read_keco},
    "kosha": {"name": "산업안전보건공단", "title": "한국산업안전보건공단 물질안전보건자료 조회 서비스",
              "page": "https://www.data.go.kr/data/15157612/openapi.do", "url": KOSHA_URL, "lookup": lookup_kosha, "read": read_kosha},
}


def status_of(source, items):
    if not items:
        return MISSING
    return FOUND if SOURCES[source]["read"](items)["classes"] else NO_CLASS


def merge_status(statuses):
    """여러 자료를 함께 썼을 때. 한 곳에서라도 찾으면 찾은 것이고, 못 찾았는데 실패가 섞였으면 실패다."""
    return next(s for s in (FOUND, FAILED, NO_CLASS, MISSING) if s in statuses)


# ---------------------------------------------------------------- 집계 · 보고서
def doc_rows(docs, status):
    """혼합물(성분 2건 이상) 문서별 조회 범위."""
    rows = []
    for d in docs:
        ing = d["ingredients"]
        if len(ing) < 2:
            continue
        st = [status[i["cas"]] if i["cas"] else "CAS 없음" for i in ing]
        rows.append({"doc_id": d["doc_id"], "split": d["split"], "n": len(ing), "found": st.count(FOUND),
                     "no_cas": st.count("CAS 없음"), "has_ghs": d["has_ghs"]})
    return rows


def pct(a, b):
    return f"{a}/{b} ({a / b:.0%})" if b else "0/0"


DOC_TESTS = (("모든 성분의 분류를 찾음", lambda r: r["found"] == r["n"]),
             ("일부 성분만 찾음", lambda r: 0 < r["found"] < r["n"]),
             ("한 성분도 못 찾음", lambda r: r["found"] == 0),
             ("CAS 없는 성분이 있음", lambda r: r["no_cas"] > 0))


def build_report(docs, cas_info, results, errors, fetched):
    """results · errors는 {자료: {cas: ...}}. → (보고서, {자료: {cas: 상태}})"""
    status = {s: {c: FAILED if c in errors[s] else status_of(s, results[s][c]) for c in cas_info} for s in SOURCES}
    cols = {SOURCES[s]["name"]: status[s] for s in SOURCES}
    cols["둘 중 하나라도"] = merged = {c: merge_status([status[s][c] for s in SOURCES]) for c in cas_info}
    n, head = len(cas_info), " | ".join(cols)
    lines = [
        "# 공개 GHS 분류 자료 조회 범위", "",
        *[f"- {v['name']}: [{v['title']}]({v['page']}), 조회일 {fetched[s]}" for s, v in SOURCES.items()],
        f"- 대상: train · val {len(docs)}건의 성분 CAS {n}개(중복 제외)",
        "- \"없음\" · \"물질만 있음\"은 이 자료에 분류가 없다는 뜻이다. **유해성이 없다는 뜻이 아니므로** 검증에서는 근거 부족으로 다뤄야 한다.",
        "- 산업안전보건공단 자료는 참고용이다. 문서와 달라도 문서가 틀렸다고 단정할 수 없다.",
        "- 생성: `python3 scripts/check_ghs_coverage.py`", "",
        "## CAS 단위", "", f"| 결과 | {head} |", "|---|" + "---|" * len(cols),
        *[f"| {s} | " + " | ".join(pct(list(st.values()).count(s), n) for st in cols.values()) + " |"
          for s in (FOUND, NO_CLASS, MISSING, FAILED)]]
    for title, keep in (("혼합물 문서 단위(성분 2건 이상)", lambda r: True), ("2항 분류가 있는 혼합물만", lambda r: r["has_ghs"])):
        rows = {k: [r for r in doc_rows(docs, st) if keep(r)] for k, st in cols.items()}
        lines += ["", f"## {title}", "", f"| 조건 | {head} |", "|---|" + "---|" * len(cols),
                  *[f"| {name} | " + " | ".join(pct(sum(map(test, r)), len(r)) for r in rows.values()) + " |" for name, test in DOC_TESTS]]
    lines += ["", "- 두 표 모두 위 세 줄은 서로 겹치지 않는다. 마지막 줄은 겹칠 수 있다.", "",
              "## 어느 자료에서도 분류를 못 찾은 CAS(문서 수 많은 순)", "",
              "| CAS | 성분명(정답 표기) | 문서 | " + " | ".join(v["name"] for v in SOURCES.values()) + " |", "|---|---|---|" + "---|" * len(SOURCES)]
    for c in sorted((c for c in cas_info if merged[c] != FOUND), key=lambda c: -len(cas_info[c]["docs"])):
        name = cas_info[c]["names"].most_common(1)[0][0] or ""
        lines.append(f"| {c} | {name.replace('|', '/')} | {len(cas_info[c]['docs'])} | " + " | ".join(status[s][c] for s in SOURCES) + " |")
    failed = sum(map(len, errors.values()))
    if failed:
        lines += ["", f"> 조회 실패 {failed}건이 있어 위 수치는 확정이 아니다. 다시 돌리면 실패한 건만 조회한다."]
    return "\n".join(lines) + "\n", status


def write_csv(path, cas_info, results, errors, status):
    fields = ["signal", "m_factor", "classes", "h_codes", "note"]
    with open(path, "w", encoding="utf-8", newline="") as f:
        w = csv.writer(f, lineterminator="\n")
        w.writerow(["cas", "chemical_name", "n_docs", "source", "status", *fields, "error"])
        for c, info in cas_info.items():
            for s, v in SOURCES.items():
                r = v["read"](results[s].get(c, []))
                w.writerow([c, info["names"].most_common(1)[0][0], len(info["docs"]), s, status[s][c],
                            *["|".join(r[k]) for k in fields], errors[s].get(c, "")])


def fetch_source(source, targets, key, refresh, sleep):
    """한 자료를 조회한다 → (results, errors, 조회일 집합). 키 · 한도 오류는 FatalApiError를 그대로 올린다."""
    src, cache = SOURCES[source], REF_DIR / f"{source}_ghs"
    results, errors, dates = {}, {}, set()

    def get(url, params):
        try:
            return request(url, params, key)
        finally:
            time.sleep(sleep)

    for n, cas in enumerate(targets, 1):
        path = cache / f"{cas}.json"
        if path.exists() and not refresh:
            saved = json.loads(path.read_text(encoding="utf-8"))
        else:
            try:
                items = src["lookup"](cas, get)
            except FatalApiError as e:
                raise FatalApiError(f"{src['name']} {cas} — {e}. 활용신청: {src['page']}") from None
            except ApiError as e:
                errors[cas] = str(e)
                print(f"[{source} {n}/{len(targets)}] {cas} {FAILED}: {e}", flush=True)
                continue
            saved = {"cas": cas, "fetched_at": datetime.datetime.now().astimezone().isoformat(timespec="seconds"),
                     "source": src["url"], "items": items}
            cache.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(saved, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            print(f"[{source} {n}/{len(targets)}] {cas} {status_of(source, items)} (분류 {len(src['read'](items)['classes'])}개)", flush=True)
        results[cas] = saved["items"]
        dates.add(saved["fetched_at"][:10])
    return results, errors, dates


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--dry-run", action="store_true", help="요청 없이 대상 건수만 보여 준다")
    ap.add_argument("--source", choices=list(SOURCES), help="한 자료만 조회(점검용, 보고서를 만들지 않음)")
    ap.add_argument("--limit", type=int, help="앞에서 N건만 조회(점검용, 보고서를 만들지 않음)")
    ap.add_argument("--refresh", action="store_true", help="저장해 둔 결과를 쓰지 않고 다시 조회")
    ap.add_argument("--sleep", type=float, default=0.1, help="요청 사이 간격(초)")
    args = ap.parse_args(argv)
    if args.limit is not None and args.limit < 1:
        ap.error("--limit은 1 이상")

    docs = load_docs()
    cas_info = collect_cas(docs)
    targets = list(cas_info)[:args.limit]
    sources = [args.source] if args.source else list(SOURCES)
    cached = {s: 0 if args.refresh else sum((REF_DIR / f"{s}_ghs" / f"{c}.json").exists() for c in targets) for s in sources}
    print(f"train · val {len(docs)}건, CAS {len(cas_info)}개 중 대상 {len(targets)}개(저장된 결과 "
          + " · ".join(f"{s} {n}개" for s, n in cached.items()) + ")")
    if args.dry_run:
        return 0
    key = read_key()
    if not key and min(cached.values()) < len(targets):
        print(f".env에 {KEY_NAME}가 없다. " + " · ".join(SOURCES[s]["page"] for s in sources) + " 에서 활용신청한 키를 넣을 것")
        return 2

    results, errors, fetched = {}, {}, {}
    for s in sources:
        try:
            results[s], errors[s], dates = fetch_source(s, targets, key, args.refresh, args.sleep)
        except FatalApiError as e:
            print(f"중단: {e}")
            return 2
        fetched[s] = " ~ ".join(sorted({min(dates), max(dates)})) if dates else "없음"
        print(f"{s}: 조회 {len(results[s])}개 · 실패 {len(errors[s])}개")

    if args.limit is None and args.source is None:
        text, status = build_report(docs, cas_info, results, errors, fetched)
        (REPORT_DIR / "ghs_coverage.md").write_text(text, encoding="utf-8")
        write_csv(REPORT_DIR / "ghs_coverage.csv", cas_info, results, errors, status)
        print("→ report/ghs_coverage.md · report/ghs_coverage.csv")
    return 1 if any(errors.values()) else 0


if __name__ == "__main__":
    sys.exit(main())
