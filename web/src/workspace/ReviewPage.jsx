import { useEffect, useRef } from "react";
import { API_MODE, source } from "./api.js";
import { FIELD_DEFS, sourceText } from "./data.js";
import { FIELD_STATE, canConfirmMatched, casLabel, count, effective, fieldState, mixtureMismatch, reviewReasons, unverifiedHazard, warningCount } from "./model.js";
import { useWorkspace } from "./WorkspaceContext.jsx";
import { Button, FieldValue, Icon, Multiline, Progress } from "./ui.jsx";
import { MixtureCheck, MixtureHint } from "./MixtureCheck.jsx";
import PreviewPanel from "./PreviewPanel.jsx";

// 추출 텍스트(모델이 읽은 1~3항 원문)는 필드 검토의 "원문 텍스트"에서만 본다. 왼쪽 패널은 원본 PDF 전용
function SourceText({ doc }) {
  const { state } = useWorkspace();
  const body = useRef(null);
  const field = FIELD_DEFS.find(item => item.key === state.field);
  const rule = doc.rule_results?.[state.field];
  const snippet = doc.reviews?.[state.field]?.evidence?.source_text || rule?.source_text;
  useEffect(() => { if (body.current) body.current.scrollTop = 0; }, [doc.id]);
  return <div className="source-text-view review-source-text" ref={body}>
    <div className="source-reading-note"><Icon name="document" /><div><strong>추출된 원문 · 1~3항</strong><p>모델이 읽은 텍스트입니다. 필드를 고르면 그 근거가 위에 표시되고, 왼쪽 PDF는 근거 쪽으로 이동합니다.</p></div></div>
    {snippet && <section className="source-focus" data-source={state.field}><div><span>선택한 필드의 근거</span><b>{field?.label} · {rule?.page ? `원문 ${rule.page}쪽` : rule?.section || "위치 미제공"}</b></div><pre>{snippet}</pre></section>}
    {doc.source_text?.trim() ? <article className="source-transcript"><header><h3>원문 전체</h3><span>추출 결과와 대조해 주세요</span></header><pre>{doc.source_text}</pre></article> : <div className="extracted-text">{FIELD_DEFS.map(item => <section data-source={item.key} key={item.key} className={`text-section ${item.key === state.field ? "highlighted" : ""}`}><h3>{item.section} · {item.label}</h3><p>{doc.rule_results?.[item.key]?.source_text || (doc.source ? sourceText(doc.source, item.key) : "원문 텍스트가 제공되지 않았습니다.")}</p></section>)}</div>}
  </div>;
}


const displayName = { ingredients: "구성성분", ghs_classification: "GHS 분류", hazard_statements: "유해 · 위험 문구" };
const fieldName = field => displayName[field.key] || field.label;

function ReviewDocumentHeader({ doc }) {
  const { state, patch, navigate } = useWorkspace();
  const values = effective(doc);
  const meta = [doc.file_name, values.supplier.company_name || "공급자 미기재", doc.revision_date || "개정일 미기재", doc.page_count ? `${doc.page_count}쪽` : "페이지 미확인", doc.language || "언어 미확인"];
  function search(event) {
    event.preventDefault();
    patch({ query: new FormData(event.currentTarget).get("query")?.trim() || "", page: 1 });
    navigate("documents");
  }
  return <header className="review-document-header workspace-page-header">
    <div className="review-document-heading workspace-page-heading">
      <div className="review-context-label workspace-page-eyebrow"><span>문서 검토</span>{source.mode === "results" && <b>저장된 실험 결과</b>}{!API_MODE && source.mode !== "results" && <b>예시 문서</b>}{doc.model_name && <b>{doc.model_name}</b>}</div>
      <div className="review-title-row"><h1 className="workspace-page-title">{values.product_name.value || doc.file_name}</h1><span className="pdf-badge">{doc.pdf_url || doc.source ? "PDF" : "TEXT"}</span></div>
      <div className="review-document-meta workspace-page-support">{meta.map((item, index) => <span key={index}>{index === 0 && <Icon name="document" />}{item}</span>)}</div>
    </div>
    <div className="review-header-tools workspace-page-actions">
      <div className="review-search-row">
        <form className="review-search" role="search" onSubmit={search}><Icon name="search" /><input name="query" type="search" defaultValue={state.query} aria-label="문서 검색" placeholder="문서명, 공급자, CAS 번호 검색" /></form>
        <Button action="upload" className="review-upload-button" aria-label="새 PDF 문서 업로드" disabled={state.busy}><span className="review-upload-mark"><Icon name="plus" /></span><span>새 문서</span></Button>
      </div>
      <div className="review-progress"><span>검토 진행</span><Progress doc={doc} /><strong>{count(doc)} / 5 확정</strong></div>
    </div>
  </header>;
}

function StateBadge({ doc, field }) {
  const state = fieldState(doc, field.key);
  return <span className={`state-badge is-${state}`}>{FIELD_STATE[state]}</span>;
}

// 맨 위 요약: 남은 일과 먼저 볼 항목
function ReviewSummary({ doc }) {
  const { state } = useWorkspace();
  const warnings = warningCount(doc);
  const left = FIELD_DEFS.length - count(doc);
  const ready = FIELD_DEFS.filter(field => canConfirmMatched(doc, field.key)).length;
  const title = !left ? "모든 항목을 확정했습니다" : warnings ? `먼저 확인할 항목이 ${warnings}개 있습니다` : `확정할 항목이 ${left}개 남았습니다`;
  return <section className="review-summary" aria-label="검토 요약">
    <div className="review-summary-heading"><div><h3>{title}</h3><p>{left ? "항목을 누르면 왼쪽 원문이 근거 쪽으로 이동합니다." : "‘검토 완료 · 저장’을 누르면 저장됩니다."}</p></div>
      {ready > 0 && <Button action="confirm-matched" className="review-confirm-all" disabled={state.busy}>원문에서 찾은 {ready}개 한 번에 확정</Button>}</div>
    <div className="review-summary-fields">{FIELD_DEFS.map(field => {
      const value = fieldState(doc, field.key);
      return <Button key={field.key} action="open-field" data-field={field.key} className={`review-summary-field is-${value} ${state.field === field.key ? "is-active" : ""}`} aria-current={state.field === field.key ? "true" : undefined}><span>{fieldName(field)}</span><small>{FIELD_STATE[value]}</small></Button>;
    })}</div>
  </section>;
}

function IngredientTable({ doc, items }) {
  return <table className="review-value-table"><thead><tr><th>성분명</th><th>CAS 번호</th><th>함유량(%)</th></tr></thead>
    <tbody>{items.map((item, i) => <tr key={i}><td>{item.chemical_name || `성분 ${i + 1}`}</td><td className={item.cas_number || item.is_substitute_data || doc.confirmed_fields.includes("ingredients") ? "" : "is-missing"}>{casLabel(doc, item)}</td><td>{item.content || "—"}</td></tr>)}</tbody></table>;
}

// 원문 근거에서 찾지 못한 문구는 여기서 삭제하거나 근거 위치를 지정한다
function HazardTable({ doc, items }) {
  const { state } = useWorkspace();
  return <table className="review-value-table hazard-values"><tbody>{items.map((item, i) => {
    const missing = unverifiedHazard(doc, item);
    return <tr key={`${item.code || "none"}-${i}`} className={missing ? "is-unverified" : ""}><td className="hazard-code">{item.code || "코드 없음"}</td><td>{item.text}{missing && <div className="hazard-row-actions"><span>원문 근거에서 찾지 못했습니다.</span><Button action="delete-hazard" data-index={i} className="hazard-action" disabled={state.busy}>삭제</Button><Button action="keep-hazard" className="hazard-action" disabled={state.busy}>다른 페이지에서 찾기</Button></div>}</td></tr>;
  })}</tbody></table>;
}

function ReviewField({ doc, field }) {
  const { state, toggleConfirm } = useWorkspace();
  const key = field.key;
  const selected = state.field === key && state.expandedField === key;
  const confirmed = doc.confirmed_fields.includes(key);
  const value = effective(doc)[key];
  const rule = doc.rule_results?.[key];
  const evidence = doc.reviews?.[key]?.evidence;
  const page = evidence?.page || rule?.page;
  const place = page ? `${page}쪽` : rule?.section;
  const reasons = confirmed ? [] : reviewReasons(doc, key);
  const locked = doc.pending_extraction || state.busy;
  const unresolved = key === "hazard_statements" && value.some(item => unverifiedHazard(doc, item));
  return <article className={`review-field is-${fieldState(doc, key)} ${selected ? "is-selected" : ""}`} data-card={key}>
    <header>
      <Button action="field" data-field={key} className="review-field-title" aria-expanded={selected} title={selected ? "근거 접기" : "근거 보기"}><Icon name="chevron" /><strong>{fieldName(field)}</strong>{Array.isArray(value) && value.length > 0 && <span>{value.length}개</span>}</Button>
      <StateBadge doc={doc} field={field} />
      <div className="review-field-buttons">
        <Button action="edit-field" data-field={key} className="review-edit" aria-label={`${fieldName(field)} 수정`} disabled={locked}><Icon name="edit" />수정</Button>
        <button type="button" className={`review-confirm ${confirmed ? "is-done" : ""}`} aria-pressed={confirmed} aria-label={`${fieldName(field)} ${confirmed ? "확정 취소" : "확정"}`} title={unresolved ? "원문에서 찾지 못한 문구를 먼저 처리해 주세요" : confirmed ? "누르면 확정을 취소합니다" : undefined} disabled={locked || (unresolved && !confirmed)} onClick={() => toggleConfirm(key, !confirmed)}><Icon name="check" />{confirmed ? "확정됨" : "확정"}</button>
      </div>
    </header>
    {reasons.length > 0 && <ul className="review-reasons">{reasons.map((reason, i) => <li key={i}>{reason}</li>)}</ul>}
    <div className="review-field-body">{key === "ingredients" && value.length ? <IngredientTable doc={doc} items={value} /> : key === "hazard_statements" && value.length ? <HazardTable doc={doc} items={value} /> : <FieldValue doc={doc} field={key} />}</div>
    {key === "ghs_classification" && mixtureMismatch(doc.mixture_check).length > 0 && <p className="review-field-hint"><MixtureHint check={doc.mixture_check} /></p>}
    {selected && <div className="review-evidence"><b>원문 근거{place ? ` · ${place}` : ""}</b><Multiline>{evidence?.source_text || rule?.source_text || "연결된 근거가 없습니다. 왼쪽 원문에서 직접 확인해 주세요."}</Multiline>{key === "ghs_classification" && <MixtureCheck check={doc.mixture_check} edited={Boolean(doc.reviews?.ingredients || doc.reviews?.ghs_classification)} />}</div>}
  </article>;
}

function ReviewPanel({ doc }) {
  const { state, patch } = useWorkspace();
  return <section className="review-panel-refresh" aria-label="필드 검토">
    <div className="review-panel-heading"><div className="review-panel-heading-copy"><h2>필드 검토</h2><span aria-hidden="true">›</span><p>1~3항의 핵심 정보를 확인하고 필요 시 수정하세요.</p></div><div className="review-panel-actions"><Button action="result-tab" data-tab={state.resultTab === "text" ? "fields" : "text"} className="review-utility-button" aria-pressed={state.resultTab === "text"}>{state.resultTab === "text" ? "필드 보기" : "원문 텍스트"}</Button><Button action="result-tab" data-tab={state.resultTab === "json" ? "fields" : "json"} className="review-utility-button" aria-pressed={state.resultTab === "json"}>{state.resultTab === "json" ? "필드 보기" : "JSON 보기"}</Button><button type="button" className="review-utility-button" aria-pressed={state.onlyPending} onClick={() => patch({ onlyPending: !state.onlyPending })}>{state.onlyPending ? "전체 보기" : "미확정만"}</button></div></div>
    {doc.pending_extraction && <div className="inline-notice">업로드한 PDF의 로컬 미리보기입니다. 실제 추출에는 API 연결이 필요합니다.</div>}
    {state.resultTab === "text" ? <SourceText doc={doc} /> : state.resultTab === "json" ? <div className="review-json-panel"><div><span>담당자 수정값을 반영한 JSON</span><Button action="download-raw" className="review-utility-button">모델 원본 다운로드</Button></div><pre>{JSON.stringify(effective(doc), null, 2)}</pre></div> : <div className="review-cards">{!doc.pending_extraction && <ReviewSummary doc={doc} />}{FIELD_DEFS.filter(field => !state.onlyPending || !doc.confirmed_fields.includes(field.key)).map(field => <ReviewField key={field.key} doc={doc} field={field} />)}{state.onlyPending && count(doc) === 5 && <div className="review-all-done">모든 핵심 필드의 검토가 완료되었습니다.</div>}</div>}
  </section>;
}

export default function ReviewPage({ doc }) {
  const { state } = useWorkspace();
  const index = FIELD_DEFS.findIndex(field => field.key === state.field);
  return <div className="review-screen"><ReviewDocumentHeader doc={doc} /><main id="main" className="review-layout"><PreviewPanel doc={doc} /><ReviewPanel doc={doc} /></main><footer className="review-footer"><div className="review-footer-left"><Button action="prev-field" className="review-nav-button review-prev" disabled={index <= 0}><Icon name="left" /> 이전</Button>{state.dirtyDocuments.has(doc.id) && <span className="unsaved-indicator">저장하지 않은 변경사항</span>}</div><div className="review-step"><strong>{index + 1} / {FIELD_DEFS.length}</strong><div className="review-step-track" aria-hidden="true">{FIELD_DEFS.map((field, step) => <i key={field.key} className={`${doc.confirmed_fields.includes(field.key) ? "is-confirmed" : ""} ${step === index ? "is-active" : ""}`} />)}</div><span className="review-step-label">{fieldName(FIELD_DEFS[index])} 검토 중</span></div><div className="review-footer-actions"><Button action="next-field" className="review-nav-button review-next" disabled={index >= FIELD_DEFS.length - 1}>다음 <Icon name="right" /></Button><div className="review-commit-actions"><Button action="download-json" className="review-download" disabled={doc.pending_extraction || state.busy}><Icon name="download" /> JSON 다운로드</Button><Button action="save" className="primary review-complete" disabled={state.busy || doc.pending_extraction}><Icon name="check" /> {state.busy ? "저장 중…" : count(doc) === FIELD_DEFS.length ? "검토 완료 · 저장" : `남은 ${FIELD_DEFS.length - count(doc)}개 확인하기`}</Button></div></div></footer><p className="sr-only">{API_MODE ? "실제 문서 검토 화면" : "예시 데이터 화면"}</p></div>;
}
