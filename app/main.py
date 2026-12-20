"""
[양세윤] FastAPI — 검토 화면(web/)의 API 모드(workspace.html?mode=api)가 부르는 서버. SQLite(app/db.py)에 적재 · 확정 저장.

  python3 -m app.main load-val     # 저장된 val 출력(qlora_r1 · base_fs)을 DB에 적재 — "재생 결과", 이미 있으면 건너뜀
  python3 -m app.main serve        # http://127.0.0.1:8000
  python3 -m app.worker            # 추출 워커(모델은 여기에 올린다). Redis가 필요하다 — web/README.md "추출 서버"
  cd web && npm run dev            # → http://localhost:5173/workspace.html?mode=api (vite가 API 경로를 8000으로 넘김)

엔드포인트(plan 7절)
  GET  /documents       DB 문서 → 화면 Document 모양(extraction · rule_results · reviews · confirmed_fields)
  GET  /documents/{id}  문서 1건(같은 모양). MCP 서버(app/mcp_server.py)가 쓴다
  POST /extract         PDF 업로드 → 1~3항 텍스트 확인 → 작업 접수(바로 응답). 워커가 모델(r1 QLoRA 또는 Base few-shot) → Rule Engine → 4개 테이블 적재
  GET  /jobs            진행 중 · 최근 실패한 작업, 워커 상태
  GET  /jobs/{id}       작업 1건. 성공했으면 document 포함
  POST /confirm         담당자 확정값 → msds_reviews
  POST /owner           문서 담당자 지정(팀원 목록 TEAM 또는 미지정) → meta/{document_id}.json의 owner
  POST /compare         val 실험 비교표(app/web_results.build_compare — test 수치 아님)
  POST /ask             MSDS 1~16항 RAG 질의응답(근거 · LangGraph 실행 경로 포함)
  GET  /files/{id}.pdf  업로드한 PDF(원문 보기)

저장 위치는 data/db/(git 제외, MSDS_DATA_DIR로 변경): msds.sqlite(MSDS_DATABASE_URL을 주면 대신 PostgreSQL), uploads/(업로드 PDF), meta/{document_id}.json(1~3항 텍스트 · 근거 ·
쪽수 · 출처 · 생성 시간). 테이블 · 열은 동결이라, 화면에 필요한데 테이블에 없는 값은 meta에 둔다.
업로드 1건은 작업 1건(extraction_jobs, app/jobs.py)으로 남는다. 실패한 작업도 사유와 함께 남는다.

msds_reviews의 field_path: 필드 키(product_name · ingredients · …) 한 행 + 필요할 때 list_status.{키} ·
{키}.evidence · {키}.resolved 행. 한 번 저장한 행은 같은 confirmed_at으로 묶고, 화면에는 마지막 저장분을 보여 준다.

- 재생 결과(load-val)는 모델을 다시 돌린 것이 아니라 저장된 val 출력을 적재한 것이다. 화면의 구분 · 모델 칸에 표시한다.
- test 문서는 이 서버에 올리지 않는다. report/test_manifest.csv(봉인 해시)에 있는 파일은 업로드를 거부한다.
- 모델 출력이 JSON이 아니어도 DB에는 원본 출력으로 적재하고(조용히 버리지 않음) 작업은 실패(INVALID_OUTPUT)로 남긴다.
"""
from __future__ import annotations

import csv
import hashlib
import json
import logging
import os
import re
import sys
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from fastapi import Body, FastAPI, File, Form, HTTPException, Query, Request, Response, UploadFile  # noqa: E402
from fastapi.responses import FileResponse, JSONResponse  # noqa: E402

from app import job_queue, jobs  # noqa: E402
from app.backends import MODELS  # noqa: E402
from app.db import (  # noqa: E402
    DATA_TABLES, Unavailable, all_documents, child_rows, columns, count_rows, get_document, hash_file, insert_confirmation,
    insert_extraction, open_db, page_rows, storable, transaction)
from app.pipeline_run import _log_failure, get_text  # noqa: E402
from app.rules.engine import run_rules  # noqa: E402
from app.rules.mixture import mixture_check  # noqa: E402
from app.settings import DEFAULT_QLORA_LABEL, data_dir, database_url, qlora_label  # noqa: E402
from app.web_results import CORE_FIELDS, _missing_keys, _pdf_pages, _read_jsonl, build_compare, field_rule_results  # noqa: E402
from core.repair import DEFAULT_REPAIR, repair_output  # noqa: E402
from core.schema import check_schema, extract_json  # noqa: E402

DB_DIR = data_dir()
DB_PATH = DB_DIR / "msds.sqlite"
UPLOADS = DB_DIR / "uploads"
META = DB_DIR / "meta"
TEST_MANIFEST = ROOT / "report" / "test_manifest.csv"
MAX_UPLOAD = 30 * 1024 * 1024
BASE_LABEL = "Base few-shot (k=2)"


def model_label(model_name: str, replay: bool = False) -> str:
    """DB model_name → 화면 표시 이름. 저장된 val 출력(replay)은 실제로 r1 출력이라 설정과 관계없이 r1로 적는다."""
    if model_name == "qlora":
        return DEFAULT_QLORA_LABEL if replay else qlora_label()
    return BASE_LABEL if model_name == "base" else model_name


REPLAY = {"qlora_r1": "qlora", "base_fs": "base"}  # 저장된 val 출력 폴더 → DB model_name
_SHA = re.compile(r"\b[0-9a-f]{64}\b")

log = logging.getLogger("msds.api")
app = FastAPI(title="MSDS 1~3항 추출 · 검토 API")


# ---------------------------------------------------------------- 저장소
def db():
    return open_db(database_url() or DB_PATH, jobs.JOBS_SQL)


def db_unavailable(request: Request, issue: Exception) -> JSONResponse:
    log.error("DB를 쓸 수 없습니다(%s %s): %s", request.method, request.url.path, issue)
    return JSONResponse({"detail": "DB를 쓸 수 없습니다. 잠시 뒤 다시 시도해 주세요."}, 503)


for _error in Unavailable:
    app.add_exception_handler(_error, db_unavailable)


TEAM = ("어채은", "양세윤", "강덕우", "김건하")  # 문서 담당자로 고를 수 있는 사람(plan 11절 역할표)
NO_OWNER = "미지정"


def write_atomic(path: Path, data: bytes) -> None:
    """임시 파일에 다 쓴 뒤 이름을 바꾼다 — 쓰다가 멈춰도 반쯤 쓴 파일이 최종 이름으로 남지 않는다."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.parent / f".tmp-{uuid.uuid4().hex}"
    try:
        with open(tmp, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def write_meta(document_id: int, meta: dict) -> None:
    write_atomic(META / f"{document_id}.json", json.dumps(meta, ensure_ascii=False).encode("utf-8"))


def upload_path(sha: str, name: str) -> Path:
    return UPLOADS / sha[:16] / name


def store_upload(data: bytes, sha: str, name: str) -> Path:
    """업로드 PDF를 uploads/{해시 앞 16자}/{파일명}에 둔다. 같은 내용이 온전히 있으면 다시 쓰지 않는다."""
    path = upload_path(sha, name)
    if not (path.is_file() and hash_file(path) == sha):
        write_atomic(path, data)
    return path


def read_meta(document_id: int) -> dict:
    path = META / f"{document_id}.json"
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}


def sealed_hashes() -> set[str]:
    """봉인된 test 파일 해시(report/test_manifest.csv 안의 sha256 전부).
    읽지 못하면 막을 문서를 알 수 없으므로 빈 집합으로 넘어가지 않고 멈춘다."""
    found = set(_SHA.findall(TEST_MANIFEST.read_text(encoding="utf-8"))) if TEST_MANIFEST.is_file() else set()
    if not found:
        raise RuntimeError(f"봉인 해시 목록을 읽지 못했습니다: {TEST_MANIFEST}. 봉인 문서를 막을 수 없어 멈춥니다.")
    return found


def read_output(raw: str) -> tuple[Any, Any]:
    """모델 원본 → (JSON, 오류). 저장할 수 없는 글자는 DB에 넣을 때와 같게 바꾼다(화면 응답도 이 글자를 보내지 못한다)."""
    obj, err = extract_json(raw)
    return storable(obj), err


def ingest(conn, pdf_path: Path, model_name: str, raw: str, text: str, key: str, meta: dict,
           job: Optional[tuple[str, int]] = None) -> tuple[int, bool]:
    """모델 출력 1건 → 4개 테이블 + meta. → (document_id, 화면에 보일 수 있는지).
    DB 적재 규칙은 app/pipeline_run.run_pdf와 같다(스키마를 어기면 문서 행만, rule_json에 사유).
    출력 보정(core/repair.py)은 run_pdf와 같다: 테이블 · Rule Engine · 화면에는 보정본, raw_json에는 모델 원본.
    job=(작업 ID, 시도 번호)를 주면 결과 저장과 작업 완료가 한 트랜잭션이다. 이미 넘어간 작업이면 JobLost이고 아무것도 저장하지 않는다."""
    obj, err = read_output(raw)
    obj, repair_used = repair_output(obj, text)
    if obj is None:
        parsed, rule_result = None, {"review_status": "SCHEMA_ERROR", "reason_code": "FORMAT_ERROR", "detail": str(err)}
    else:
        ok, errors = check_schema(obj)
        parsed = obj if ok else None
        rule_result = (run_rules(obj, source_text=text, doc_id=key) if ok
                       else {"review_status": "SCHEMA_ERROR", "reason_code": "SCHEMA_INVALID", "detail": errors})
    if obj is not None:
        # 참고 정보 — review_status에는 넣지 않는다. 다른 칸의 형식 오류로 스키마를 어긴 출력도 계산한다(web_results와 같은 조건)
        rule_result["mixture_check"] = mixture_check(obj)
    rule_result["repair"] = {"version": DEFAULT_REPAIR, "rules": {r: repair_used.count(r) for r in sorted(set(repair_used))}}
    shown = obj is not None and not _missing_keys(obj)
    pages = _pdf_pages(pdf_path)
    meta = {**meta, "key": key, "source_text": text, "page_count": len(pages) if pages else None,
            "rule_results": field_rule_results(obj, text, key, pages) if shown else {}}
    file_hash = hash_file(pdf_path)
    # 오래 걸리는 계산은 위에서 끝냈다. meta는 커밋 직전에 써서, 근거 없는 문서가 DB에 남지 않게 한다
    with transaction(conn):
        document_id = insert_extraction(conn, pdf_path.name, file_hash, model_name, raw, parsed, rule_result)
        if job:
            jobs.finish(conn, *job, document_id=document_id, error_code=None if shown else jobs.INVALID_OUTPUT,
                        error_detail=None if shown else "모델 출력이 올바른 JSON이 아닙니다.")
        write_meta(document_id, meta)
    return document_id, shown


# ---------------------------------------------------------------- DB → 화면 Document
def _load(value: Optional[str]) -> Any:
    if value is None:
        return None
    try:
        return json.loads(value)
    except ValueError:
        return value  # "기재" 같은 문자열은 그대로 저장돼 있다


def _fmt(iso: Optional[str]) -> Optional[str]:
    return datetime.fromisoformat(iso).astimezone().strftime("%Y.%m.%d %H:%M") if iso else None


def latest_reviews(conn, document_id: int) -> tuple[dict, list, Optional[str]]:
    """마지막 저장분(같은 confirmed_at) → (reviews, confirmed_fields, 저장 시각)."""
    rows = child_rows(conn, "msds_reviews", document_id)
    if not rows:
        return {}, [], None
    last = max(r["confirmed_at"] for r in rows)
    batch = {r["field_path"]: r for r in rows if r["confirmed_at"] == last}
    reviews, confirmed = {}, []
    for key in CORE_FIELDS:
        if key not in batch:
            continue
        review = {"confirmed_value": _load(batch[key]["confirmed_value"]), "confirmed_at": last}
        if f"list_status.{key}" in batch:
            review["list_status"] = batch[f"list_status.{key}"]["confirmed_value"]
        if f"{key}.evidence" in batch:
            review["evidence"] = _load(batch[f"{key}.evidence"]["confirmed_value"])
        if f"{key}.resolved" in batch:
            review["resolved"] = _load(batch[f"{key}.resolved"]["confirmed_value"]) is True
        reviews[key] = review
        confirmed.append(key)
    return reviews, confirmed, last


def to_document(conn, row) -> tuple[Optional[dict], Optional[str]]:
    obj, err = read_output(row["raw_json"])
    if obj is None or _missing_keys(obj):
        return None, str(err) if obj is None else f"필수 키 없음: {_missing_keys(obj)}"
    meta = read_meta(row["id"])
    reviews, confirmed, saved_at = latest_reviews(conn, row["id"])
    replay = meta.get("origin") == "val_replay"
    label = model_label(row["model_name"], replay)
    if meta.get("backend") == "fake":
        label += " (가짜 모델)"
    key = meta.get("key")
    return {
        "id": str(row["id"]), "number": row["id"], "doc_id": key, "file_name": row["file_name"],
        "language": meta.get("language") or "미확인", "page_count": meta.get("page_count"),
        "submission_number": key or "—", "revision_date": None, "revision": row["revision"],
        "extracted_at": _fmt(meta.get("generated_at") or row["extracted_at"]),
        "updated_at": _fmt(saved_at or row["extracted_at"]), "owner": meta.get("owner") or NO_OWNER,
        "split": "val · 재생 결과" if replay else "업로드", "form": meta.get("form"),
        "model_name": f"{label} (저장된 val 출력)" if replay else label, "replay": replay,
        "generation_seconds": meta.get("seconds"), "output_tokens": meta.get("output_tokens"),
        "pdf_url": f"./pdfs/{key}.pdf" if replay else f"/files/{row['id']}.pdf",
        "source": None, "source_text": meta.get("source_text"), "extraction": obj,
        "reviews": reviews, "confirmed_fields": confirmed, "rule_results": meta.get("rule_results") or {},
        "mixture_check": (_load(row["rule_json"]) or {}).get("mixture_check"),
    }, None


def list_all(conn) -> tuple[list[dict], list[dict]]:
    docs, skipped = [], []
    for row in all_documents(conn):
        doc, reason = to_document(conn, row)
        if doc:
            docs.append(doc)
        else:
            skipped.append({"document_id": row["id"], "file_name": row["file_name"], "model_name": row["model_name"],
                            "reason": reason})
    return docs, skipped


# ---------------------------------------------------------------- 엔드포인트
@app.get("/documents")
def documents():
    conn = db()
    try:
        docs, skipped = list_all(conn)
    finally:
        conn.close()
    return {"documents": docs, "skipped": skipped}


@app.get("/documents/{document_id}")
def document(document_id: int):
    """문서 1건(GET /documents의 한 항목과 같은 모양). MCP 서버(app/mcp_server.py)가 쓴다.
    화면에 보일 수 없는 출력(JSON 파싱 실패 등)이면 document가 null이고 reason에 사유가 있다."""
    conn = db()
    try:
        row = get_document(conn, document_id)
        if row is None:
            raise HTTPException(404, f"문서가 없습니다: {document_id}")
        doc, reason = to_document(conn, row)
    finally:
        conn.close()
    return {"document": doc, "document_id": document_id, "file_name": row["file_name"],
            "model_name": row["model_name"], "reason": reason}


@app.get("/data")
def database_rows(table: str = "msds_documents", limit: int = Query(25, ge=1, le=100),
                  offset: int = Query(0, ge=0)):
    """SQLite 적재 상태를 읽기 전용으로 표시한다. 봉인된 test 파일 해시는 제외한다."""
    if table not in DATA_TABLES:
        raise HTTPException(422, f"조회할 수 있는 테이블: {', '.join(DATA_TABLES)}")
    blocked = sorted(sealed_hashes())
    conn = db()
    try:
        tables = [{"name": name, "count": count_rows(conn, name, blocked)} for name in DATA_TABLES]
        rows = page_rows(conn, table, blocked, limit, offset)
        cols = columns(conn, table)
    finally:
        conn.close()
    return {"table": table, "tables": tables, "columns": cols, "rows": rows,
            "total": next(item["count"] for item in tables if item["name"] == table),
            "limit": limit, "offset": offset}


@app.post("/extract")
def extract(response: Response, file: UploadFile = File(...), model: str = Form("qlora")):
    """PDF를 확인하고 작업을 접수한다. 추론은 워커(app/worker.py)가 한다.
    새 작업이면 202, 같은 파일 · 같은 모델이 진행 중이면 그 작업을 200으로 돌려준다."""
    if model not in MODELS:
        raise HTTPException(422, f"model은 {MODELS} 중 하나여야 합니다.")
    data = file.file.read(MAX_UPLOAD + 1)
    if len(data) > MAX_UPLOAD or not data.startswith(b"%PDF-"):
        raise HTTPException(422, "30MB 이하의 유효한 PDF만 올릴 수 있습니다.")
    sha = hashlib.sha256(data).hexdigest()
    if sha in sealed_hashes():
        raise HTTPException(403, "봉인된 test 문서입니다. 이 화면에서는 test 문서를 다루지 않습니다.")
    name = Path(file.filename or "").name
    pdf_path = store_upload(data, sha, name if name not in ("", "..") else "upload.pdf")

    text, reason = get_text(pdf_path, None)
    if text is None:
        _log_failure(reason or "TEXT_EXTRACTION_FAILED", pdf_path, model, DB_DIR)
        raise HTTPException(422, f"1~3항 텍스트를 뽑지 못했습니다: {reason} (data/db/_failures.csv에 기록)")
    conn = db()
    try:
        job, created = jobs.submit(conn, pdf_path.name, sha, model)
        # 먼저 DB에 기록했으므로 큐에 넣지 못해도 접수는 성공이다(app/job_queue.py)
        if created:
            job_queue.try_send(job["id"])
        response.status_code = 202 if created else 200
        return {"job": job_view(conn, job), "created": created, "worker": job_queue.worker_state()}
    finally:
        conn.close()


def job_view(conn, job: dict) -> dict:
    code = job["error_code"]
    return {**{k: job[k] for k in ("id", "file_name", "model_name", "status", "attempt", "created_at", "started_at", "finished_at",
                                   "document_id")},
            "model_label": model_label(job["model_name"]),
            "ahead": jobs.ahead(conn, job) if job["status"] == "queued" else 0,
            "error": {"code": code, "message": jobs.MESSAGES.get(code, code), "detail": job["error_detail"]} if code else None}


@app.get("/health")
def health():
    """가벼운 상태 확인(컨테이너 헬스체크 · 모니터링용). DB 연결 실패 시 503을 돌려준다."""
    conn = db()
    try:
        conn.execute("SELECT 1").fetchone()
    finally:
        conn.close()
    return {"status": "ok", "db": "ok", "worker": job_queue.worker_state()}


@app.get("/jobs")
def list_jobs():
    """진행 중인 작업과 최근에 실패한 작업."""
    conn = db()
    try:
        return {"jobs": [job_view(conn, job) for job in jobs.to_show(conn)], "worker": job_queue.worker_state()}
    finally:
        conn.close()


@app.get("/jobs/{job_id}")
def get_job(job_id: str):
    """작업 1건. 성공했으면 document에 결과를 함께 준다."""
    conn = db()
    try:
        job = jobs.get(conn, job_id)
        if job is None:
            raise HTTPException(404, f"작업이 없습니다: {job_id}")
        doc = None
        if job["status"] == "succeeded":
            doc, _ = to_document(conn, get_document(conn, job["document_id"]))
        return {"job": job_view(conn, job), "document": doc}
    finally:
        conn.close()


@app.post("/confirm")
def confirm(body: dict = Body(...)):
    try:
        document_id = int(body.get("document_id"))
    except (TypeError, ValueError):
        raise HTTPException(422, "document_id가 필요합니다.") from None
    reviews = body.get("reviews") or {}
    keys = [k for k in body.get("confirmed_fields") or [] if k in CORE_FIELDS and isinstance(reviews.get(k), dict)]
    if not keys:
        raise HTTPException(422, "확정한 필드가 없습니다.")
    conn = db()
    try:
        row = get_document(conn, document_id)
        if row is None:
            raise HTTPException(404, f"문서가 없습니다: {document_id}")
        extracted, _ = read_output(row["raw_json"])
        extracted = extracted or {}
        rules = read_meta(document_id).get("rule_results") or {}
        at = datetime.now(timezone.utc).isoformat()
        rows = []
        for key in keys:
            review, rule = reviews[key], rules.get(key) or {}
            status, reason = rule.get("review_status"), rule.get("reason_code")
            items = [(key, extracted.get(key), review.get("confirmed_value"))]
            if "list_status" in review:
                items.append((f"list_status.{key}", (extracted.get("list_status") or {}).get(key), review["list_status"]))
            if review.get("evidence"):
                items.append((f"{key}.evidence", None, review["evidence"]))
            if "resolved" in review:
                items.append((f"{key}.resolved", None, bool(review["resolved"])))
            rows += [(path, before, after, status, reason) for path, before, after in items]
        with transaction(conn):  # 한 번에 확정한 필드는 전부 저장되거나 전부 저장되지 않는다
            for row in rows:
                insert_confirmation(conn, document_id, *row, confirmed_at=at)
    finally:
        conn.close()
    return {"document_id": document_id, "saved_rows": len(rows), "confirmed_fields": keys, "confirmed_at": at}


@app.post("/owner")
def set_owner(body: dict = Body(...)):
    try:
        document_id = int(body.get("document_id"))
    except (TypeError, ValueError):
        raise HTTPException(422, "document_id가 필요합니다.") from None
    owner = body.get("owner") or NO_OWNER
    if owner != NO_OWNER and owner not in TEAM:
        raise HTTPException(422, f"담당자는 {' · '.join(TEAM)} 또는 {NO_OWNER}만 지정할 수 있습니다.")
    conn = db()
    try:
        if get_document(conn, document_id) is None:
            raise HTTPException(404, f"문서가 없습니다: {document_id}")
    finally:
        conn.close()
    meta = read_meta(document_id)
    if owner == NO_OWNER:
        meta.pop("owner", None)
    else:
        meta["owner"] = owner
    write_meta(document_id, meta)
    return {"document_id": document_id, "owner": owner}


@app.post("/compare")
def compare(body: dict = Body(default={})):
    result = build_compare(ROOT)
    if (body or {}).get("subset", "all") != "all":
        result["note"] += " 문서 유형별 비교는 아직 없어 전체 기준으로 보여 줍니다."
    return result


@app.post("/ask")
def ask_msds(body: dict = Body(...)):
    """RAG 인덱스에 등록된 MSDS만 근거로 답한다. 봉인된 test는 인덱싱하지 않는다."""
    question = body.get("question") if isinstance(body, dict) else None
    if not isinstance(question, str) or not question.strip():
        raise HTTPException(422, "질문을 입력해 주세요.")
    question = question.strip()
    if len(question) > 1000:
        raise HTTPException(422, "질문은 1,000자 이하로 입력해 주세요.")
    from app.rag.service import RagUnavailable, get_service

    try:
        return get_service().ask(question)
    except RagUnavailable as issue:
        raise HTTPException(503, str(issue)) from None


@app.get("/files/{document_id}.pdf")
def pdf_file(document_id: int):
    conn = db()
    try:
        row = get_document(conn, document_id)
    finally:
        conn.close()
    path = UPLOADS / row["file_hash"][:16] / row["file_name"] if row else None
    if path is None or not path.is_file():
        raise HTTPException(404, "업로드한 PDF가 이 서버에 없습니다.")
    return FileResponse(path, media_type="application/pdf", headers={"Content-Disposition": "inline"})


# ---------------------------------------------------------------- 저장된 val 출력 적재(재생 결과)
def load_val() -> None:
    splits = {r["doc_id"]: r for r in csv.DictReader(open(ROOT / "data/splits.csv", encoding="utf-8-sig"))}
    sources = {r["doc_id"]: r for r in csv.DictReader(open(ROOT / "data/sources.csv", encoding="utf-8-sig"))}
    val_ids = sorted(d for d, r in splits.items() if r["split"] == "val")
    done = set()
    if META.exists():
        for p in META.glob("*.json"):
            m = json.loads(p.read_text(encoding="utf-8"))
            if m.get("origin") == "val_replay":
                done.add((m.get("key"), m.get("condition")))
    conn = db()
    added, skipped = 0, []
    try:
        for cond, model_name in REPLAY.items():
            out_dir = ROOT / "outputs" / cond / "val"
            log = {r["doc_id"]: r for r in _read_jsonl(out_dir / "_log.jsonl")}
            for doc_id in val_ids:
                if (doc_id, cond) in done:
                    continue
                out, text_path = out_dir / f"{doc_id}.json", ROOT / "data" / "text" / f"{doc_id}.txt"
                pdf = ROOT / "data" / "raw" / sources.get(doc_id, {}).get("source_file", f"{doc_id}.pdf")
                missing = [p.relative_to(ROOT).as_posix() for p in (out, text_path, pdf) if not p.is_file()]
                if missing:
                    skipped.append((cond, doc_id, f"파일 없음: {missing}"))
                    continue
                rec = log.get(doc_id) or {}
                _, shown = ingest(conn, pdf, model_name, out.read_text(encoding="utf-8"),
                                  text_path.read_text(encoding="utf-8"), doc_id, {
                                      "origin": "val_replay", "condition": cond, "seconds": rec.get("gen_time_sec"),
                                      "input_tokens": rec.get("input_tokens"), "output_tokens": rec.get("output_tokens"),
                                      "generated_at": (datetime.fromisoformat(rec["created_at"]).astimezone().isoformat()
                                                       if rec.get("created_at") else None),
                                      "language": "한국어" if splits[doc_id].get("lang") == "ko" else "영어",
                                      "form": splits[doc_id].get("form")})
                added += 1
                if not shown:
                    skipped.append((cond, doc_id, "DB에는 적재, 화면에는 안 보임(모델 출력 JSON 파싱 실패)"))
    finally:
        conn.close()
    print(f"적재 {added}건 → {database_url() or DB_PATH} (이미 있던 {len(done)}건은 건너뜀)")
    for s in skipped:
        print("  [참고]", *s)


def main(argv=None):
    import argparse

    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("command", choices=["serve", "load-val"])
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8000)
    args = ap.parse_args(argv)
    if args.command == "load-val":
        load_val()
    else:
        import uvicorn

        sealed_hashes()  # 목록이 없으면 첫 업로드까지 기다리지 않고 여기서 멈춘다
        print(f"저장 폴더: {DB_DIR} · DB: {database_url() or 'SQLite'} · 추출은 워커가 합니다(다른 터미널에서 python3 -m app.worker)", flush=True)
        uvicorn.run(app, host=args.host, port=args.port)


if __name__ == "__main__":
    main()
