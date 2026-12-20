"""MCP 서버 — Claude Desktop · Claude Code 같은 MCP 클라이언트에서 추출 · 조회 · 확정을 부른다(개인 확장, report/decisions_personal.md 2026-12-20).

기존 API(app/main.py)를 HTTP로 감싼다. 모델 · DB · 큐는 이 프로세스에 없다.
  MCP 클라이언트 ─stdio─▶ 이 서버 ─HTTP─▶ API(/extract · /jobs · /documents · /confirm) ─Redis─▶ 워커 ─▶ DB

  python3 -m app.mcp_server                      # stdio. 보통 직접 켜지 않고 MCP 클라이언트가 켠다(docs/mcp_server.md)

환경 변수
  MSDS_API_URL     API 주소(기본 http://127.0.0.1:8000). 클라우드 시연에서는 SSH 터널의 로컬 주소
  MSDS_MCP_ROOTS   extract_pdf가 읽을 수 있는 폴더(여러 개는 ':'로 구분, 기본 data/raw = train · val 원본)

- 전송은 stdio만 쓴다. API에 로그인이 없으므로 이 서버도 네트워크 포트를 열지 않는다.
- 허용 폴더 밖의 파일과 봉인된 test 문서(report/test_manifest.csv의 해시)는 API로 보내기 전에 여기서 막는다.
- 결과의 검토 상태(review_status)는 Rule Engine이 붙인 것이다. 모델 출력은 검토 보조이고, 확정은 사람이 한다.
"""
from __future__ import annotations

import hashlib
import logging
import os
import re
import sys
import time
from pathlib import Path
from typing import Any, Literal, Optional

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import anyio  # noqa: E402
import httpx  # noqa: E402
from mcp.server.mcpserver import MCPServer  # noqa: E402
from mcp.server.mcpserver.exceptions import ToolError  # noqa: E402
from mcp_types import ToolAnnotations  # noqa: E402

from core.schema import check_schema  # noqa: E402

DEFAULT_API_URL = "http://127.0.0.1:8000"
DEFAULT_ROOTS = (ROOT / "data" / "raw",)
TEST_MANIFEST = ROOT / "report" / "test_manifest.csv"
MAX_UPLOAD = 30 * 1024 * 1024  # app/main.py와 같다
MAX_WAIT = 60
CORE_FIELDS = ("product_name", "ingredients", "ghs_classification", "signal_word", "hazard_statements")
LIST_FIELDS = ("ingredients", "ghs_classification", "hazard_statements")
REFERENCE_FIELDS = ("recommended_use", "use_restrictions", "supplier")
LIST_STATUS = ("기재", "자료없음", "해당없음")
_SHA = re.compile(r"\b[0-9a-f]{64}\b")
_JOB_ID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")  # app/jobs.submit의 uuid4

INSTRUCTIONS = """MSDS(물질안전보건자료) 1~3항에서 핵심 5필드(제품명 · 성분 · GHS 분류 · 신호어 · H코드)를 추출하고 검토하는 도구입니다.
- extract_pdf로 작업을 접수하고 get_job(wait_seconds)으로 끝날 때까지 확인합니다. 추론은 별도 워커가 합니다.
- 결과의 review_status(OK · REVIEW_REQUIRED · SOURCE_CHECK_REQUIRED)와 reason_code는 Rule Engine 판정입니다. 모델 출력을 그대로 믿지 말고 근거(evidence)와 함께 사람에게 보여 주세요.
- confirm_fields는 사용자가 대화에서 어떤 값을 확정하라고 분명히 말했을 때만 부릅니다. 스스로 판단해 확정하지 않습니다.
- 모델은 원문에 적힌 값만 읽습니다. 원문에 없는 H코드 · 분류 · CAS를 지식으로 채워 넣어 확정하지 않습니다."""

mcp = MCPServer(name="msds", title="MSDS 1~3항 추출 · 검토", instructions=INSTRUCTIONS, version="1")


# ---------------------------------------------------------------- 설정
def api_url() -> str:
    return (os.getenv("MSDS_API_URL") or DEFAULT_API_URL).rstrip("/")


def allowed_roots() -> list[Path]:
    value = os.getenv("MSDS_MCP_ROOTS")
    paths = [Path(p).expanduser() for p in value.split(os.pathsep) if p.strip()] if value else list(DEFAULT_ROOTS)
    return [(p if p.is_absolute() else ROOT / p).resolve() for p in paths]


def sealed_hashes() -> set[str]:
    """봉인된 test 파일 해시. 목록을 읽지 못하면 막을 문서를 알 수 없으므로 아무것도 올리지 않는다(app/main.py와 같다)."""
    found = set(_SHA.findall(TEST_MANIFEST.read_text(encoding="utf-8"))) if TEST_MANIFEST.is_file() else set()
    if not found:
        raise ToolError(f"봉인 해시 목록을 읽지 못했습니다({TEST_MANIFEST.name}). 봉인 문서를 막을 수 없어 올리지 않습니다.")
    return found


def check_pdf(path: str) -> tuple[Path, bytes]:
    """허용 폴더 안의 PDF만 읽는다. → (실제 경로, 내용)"""
    target = Path(path).expanduser()
    if not target.is_absolute():
        raise ToolError("PDF 경로는 절대 경로로 주세요.")
    target = target.resolve()  # 링크를 따라간 실제 위치로 허용 여부를 본다
    roots = allowed_roots()
    if not any(target.is_relative_to(root) for root in roots):
        raise ToolError(f"허용된 폴더 밖의 파일입니다. 허용 폴더: {', '.join(map(str, roots))} (MSDS_MCP_ROOTS로 바꿉니다)")
    if target.suffix.lower() != ".pdf" or not target.is_file():
        raise ToolError(f"PDF 파일이 아니거나 없습니다: {target.name}")
    if target.stat().st_size > MAX_UPLOAD:
        raise ToolError("30MB 이하의 PDF만 올릴 수 있습니다.")
    data = target.read_bytes()
    if not data.startswith(b"%PDF-"):
        raise ToolError(f"PDF 형식이 아닙니다: {target.name}")
    if hashlib.sha256(data).hexdigest() in sealed_hashes():
        raise ToolError("봉인된 test 문서입니다. test 문서는 추출 서버에 올리지 않습니다.")
    return target, data


# ---------------------------------------------------------------- API 호출
async def call_api(method: str, path: str, **kwargs) -> Any:
    """API 응답 JSON. 연결 실패 · 오류 응답은 모델이 읽을 수 있는 ToolError로 바꾼다."""
    try:
        async with httpx.AsyncClient(base_url=api_url(), timeout=30) as client:
            response = await client.request(method, path, **kwargs)
    except httpx.TransportError as issue:
        raise ToolError(f"API({api_url()})에 연결할 수 없습니다. API 서버(또는 SSH 터널)가 켜져 있는지 확인하세요: "
                        f"{type(issue).__name__}") from None
    if response.status_code >= 400:
        try:
            detail = response.json().get("detail")
        except ValueError:
            detail = response.text[:300]
        raise ToolError(f"API 오류 {response.status_code}: {detail}")
    return response.json()


# ---------------------------------------------------------------- 응답 모양(모델이 읽기 쉽게 줄인다)
def job_summary(job: dict) -> dict:
    keep = ("id", "file_name", "model_name", "model_label", "status", "attempt", "ahead", "created_at", "started_at",
            "finished_at", "document_id", "error")
    return {k: job.get(k) for k in keep}


def review_summary(doc: dict) -> dict:
    """필드별 Rule Engine 판정 → {필드: 상태(사유)}"""
    out = {}
    for key in CORE_FIELDS:
        rule = (doc.get("rule_results") or {}).get(key) or {}
        status, reason = rule.get("review_status"), rule.get("reason_code")
        out[key] = f"{status}({reason})" if status and reason else status
    return out


def document_summary(doc: dict) -> dict:
    extraction = doc.get("extraction") or {}
    return {"document_id": doc.get("number"), "file_name": doc.get("file_name"), "model": doc.get("model_name"),
            "product_name": (extraction.get("product_name") or {}).get("value"), "extracted_at": doc.get("extracted_at"),
            "review_status": review_summary(doc), "confirmed_fields": doc.get("confirmed_fields") or []}


def _short(text: Optional[str], limit: int = 600) -> Optional[str]:
    return text if text is None or len(text) <= limit else text[:limit] + " …(생략)"


def document_detail(doc: dict, include_source_text: bool) -> dict:
    extraction = doc.get("extraction") or {}
    rules = doc.get("rule_results") or {}
    fields = {}
    for key in CORE_FIELDS:
        rule = rules.get(key) or {}
        fields[key] = {
            "value": extraction.get(key),
            "list_status": (extraction.get("list_status") or {}).get(key) if key in LIST_FIELDS else None,
            "review_status": rule.get("review_status"), "reason_code": rule.get("reason_code"),
            "messages": rule.get("messages") or [],
            "evidence": {"section": rule.get("section"), "page": rule.get("page"), "source_text": _short(rule.get("source_text"))},
            "confirmed": (doc.get("reviews") or {}).get(key),
        }
        if key not in LIST_FIELDS:
            fields[key].pop("list_status")
    out = {**document_summary(doc), "fields": fields,
           "reference_fields": {k: extraction.get(k) for k in REFERENCE_FIELDS},
           "mixture_check": doc.get("mixture_check"),
           "note": "review_status는 Rule Engine 판정, value는 모델 출력(보정 v1 적용)이다. 확정은 사람이 한다."}
    if doc.get("replay"):
        out["note"] += " 이 문서는 저장된 val 출력을 적재한 재생 결과다."
    if include_source_text:
        out["source_text"] = doc.get("source_text")
    return out


# ---------------------------------------------------------------- 도구
@mcp.tool(title="PDF 추출 요청", annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=True,
                                                          openWorldHint=False))
async def extract_pdf(path: str, model: Literal["qlora", "base"] = "qlora") -> dict:
    """MSDS PDF 1건의 1~3항 추출 작업을 접수한다. 결과는 get_job으로 확인한다.

    Args:
        path: 로컬 PDF의 절대 경로. 허용 폴더(MSDS_MCP_ROOTS, 기본 저장소 data/raw) 안의 파일만 된다.
        model: qlora(학습한 어댑터, 기본) 또는 base(베이스 모델 few-shot).
    """
    target, data = check_pdf(path)
    body = await call_api("POST", "/extract", data={"model": model},
                          files={"file": (target.name, data, "application/pdf")})
    job = body["job"]
    return {"job": job_summary(job), "created": body.get("created"), "worker": body.get("worker"),
            "next": f"get_job(job_id='{job['id']}', wait_seconds=30)으로 끝날 때까지 확인하세요."
                    + (" 워커가 꺼져 있어 대기 중입니다." if body.get("worker") == "off" else "")}


@mcp.tool(title="작업 상태", annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=False))
async def get_job(job_id: str, wait_seconds: int = 0) -> dict:
    """추출 작업 1건의 상태. 성공하면 문서 요약(document_id · 제품명 · 필드별 검토 상태)을 함께 준다.

    Args:
        job_id: extract_pdf가 돌려준 작업 번호.
        wait_seconds: 0~60. 작업이 끝날(succeeded · failed) 때까지 최대 이만큼 기다린다.
    """
    if not _JOB_ID.fullmatch(job_id):
        raise ToolError("job_id는 extract_pdf · list_jobs가 준 작업 번호(UUID)여야 합니다.")
    if not 0 <= wait_seconds <= MAX_WAIT:
        raise ToolError(f"wait_seconds는 0~{MAX_WAIT}초입니다.")
    deadline = time.monotonic() + wait_seconds
    while True:
        body = await call_api("GET", f"/jobs/{job_id}")
        job = body["job"]
        if job["status"] in ("succeeded", "failed") or time.monotonic() >= deadline:
            break
        await anyio.sleep(1)
    out = {"job": job_summary(job)}
    if body.get("document"):
        out["document"] = document_summary(body["document"])
        out["next"] = f"get_document(document_id={out['document']['document_id']})로 필드별 값과 근거를 봅니다."
    elif job["status"] in ("queued", "running"):
        out["next"] = "아직 끝나지 않았습니다. 잠시 뒤 다시 확인하세요."
    return out


@mcp.tool(title="작업 목록", annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=False))
async def list_jobs() -> dict:
    """진행 중이거나 최근에 실패한 추출 작업과 워커 상태(ready · loading · off · unknown)."""
    body = await call_api("GET", "/jobs")
    return {"worker": body.get("worker"), "jobs": [job_summary(j) for j in body.get("jobs", [])]}


@mcp.tool(title="문서 목록", annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=False))
async def list_documents(limit: int = 20) -> dict:
    """DB에 적재된 추출 결과 목록(최근 것부터). 문서별 제품명 · 모델 · 필드별 검토 상태 · 확정한 필드.

    Args:
        limit: 1~100.
    """
    if not 1 <= limit <= 100:
        raise ToolError("limit는 1~100입니다.")
    body = await call_api("GET", "/documents")
    docs = sorted(body.get("documents", []), key=lambda d: d.get("number") or 0, reverse=True)
    return {"total": len(docs), "documents": [document_summary(d) for d in docs[:limit]],
            "not_shown": len(body.get("skipped") or [])}


@mcp.tool(title="문서 결과", annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=False))
async def get_document(document_id: int, include_source_text: bool = False) -> dict:
    """추출 결과 1건: 핵심 5필드 값, 필드별 검토 상태(review_status · reason_code) · 근거 원문, 참고 필드, 확정 기록.

    Args:
        document_id: list_documents · get_job이 준 번호.
        include_source_text: true면 1~3항 전처리 텍스트 전체를 함께 준다(길다).
    """
    body = await call_api("GET", f"/documents/{document_id}")
    if body.get("document") is None:
        return {"document_id": document_id, "file_name": body.get("file_name"), "model_name": body.get("model_name"),
                "shown": False, "reason": body.get("reason"),
                "note": "모델 출력을 화면 모양으로 읽을 수 없습니다. 원본 출력은 DB raw_json에 있습니다."}
    return document_detail(body["document"], include_source_text)


@mcp.tool(title="검토값 확정", annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=False,
                                                         openWorldHint=False))
async def confirm_fields(document_id: int, fields: dict[str, Any], list_status: Optional[dict[str, str]] = None) -> dict:
    """사용자가 확정한 필드 값을 검토 기록(msds_reviews)에 저장한다. 사용자가 대화에서 확정하라고 분명히 말한 필드만 넣는다.

    Args:
        document_id: 확정할 문서 번호.
        fields: {필드: 확정값}. 필드는 product_name · ingredients · ghs_classification · signal_word · hazard_statements.
            확정값은 get_document의 fields.{필드}.value와 같은 모양이다(모델 값을 그대로 확정하려면 그 값을 그대로 넣는다).
        list_status: 리스트 필드(ingredients · ghs_classification · hazard_statements)의 상태를 바꿀 때만. 기재 · 자료없음 · 해당없음.
    """
    unknown = [k for k in fields if k not in CORE_FIELDS]
    if not fields or unknown:
        raise ToolError(f"확정할 수 있는 필드는 {', '.join(CORE_FIELDS)}입니다." + (f" 알 수 없는 필드: {unknown}" if unknown else ""))
    list_status = list_status or {}
    bad = {k: v for k, v in list_status.items() if k not in fields or k not in LIST_FIELDS or v not in LIST_STATUS}
    if bad:
        raise ToolError(f"list_status는 이번에 확정하는 리스트 필드에만, 값은 {' · '.join(LIST_STATUS)} 중 하나입니다: {bad}")

    current = await call_api("GET", f"/documents/{document_id}")
    if current.get("document") is None:
        raise ToolError(f"모델 출력을 읽을 수 없는 문서라 확정할 수 없습니다: {current.get('reason')}")
    # 확정값을 넣은 전체 JSON이 동결 스키마(src/schema.py)를 지키는지 저장 전에 본다
    candidate = {**current["document"]["extraction"], **fields}
    candidate["list_status"] = {**(candidate.get("list_status") or {}), **list_status}
    ok, errors = check_schema(candidate)
    if not ok:
        raise ToolError(f"확정값이 출력 스키마에 맞지 않습니다: {errors[:5]}")

    reviews = {k: {"confirmed_value": v, **({"list_status": list_status[k]} if k in list_status else {})}
               for k, v in fields.items()}
    saved = await call_api("POST", "/confirm", json={"document_id": document_id, "confirmed_fields": list(fields),
                                                     "reviews": reviews})
    return {**saved, "note": "검토 기록(msds_reviews)에 저장했습니다. 모델 원본(raw_json)은 바뀌지 않습니다."}


def main() -> None:
    logging.getLogger("httpx").setLevel(logging.WARNING)  # 호출마다 남는 요청 로그를 줄인다(stderr)
    mcp.run("stdio")


if __name__ == "__main__":
    main()
