export const ROUTES = { review: "문서 검토", documents: "문서 목록", question: "MSDS 질의", data: "데이터", compare: "실험 비교" };
export const current = state => state.documents.find(doc => doc.id === state.selectedId) || state.documents[0];
export const count = doc => doc.confirmed_fields.length;
export const status = doc => doc.pending_extraction ? "추출 대기" : count(doc) === 5 ? "확정" : count(doc) > 1 ? "검토 필요" : "미확정";

// Rule Engine의 OK는 정답과의 일치 판정이 아니다.
// source_kind "section"은 값이 없어 항목 제목 줄만 보여 준 것이라, 값(자료없음 · 해당없음 판정)을 확인해 주는 근거가 아니다.
const hasValueEvidence = rule => Boolean(rule?.source_text?.trim()) && rule.source_kind !== "section";

export function canConfirmMatched(doc, key) {
  const rule = doc.rule_results?.[key];
  return rule?.review_status === "OK" && hasValueEvidence(rule) &&
    !doc.pending_extraction && !doc.confirmed_fields.includes(key) && !doc.reviews?.[key];
}

export function reviewBadge(rule, reviewed = false, warning = false) {
  if (reviewed) return { label: "담당자 확인", tone: "confirmed" };
  if (warning) return { label: "원문 확인 필요", tone: "warning" };
  if (rule?.review_status && rule.review_status !== "OK") return { label: "검토 필요", tone: "warning" };
  if (rule?.review_status === "OK" && hasValueEvidence(rule)) return { label: "원문일치", tone: "passed" };
  return { label: rule?.review_status === "OK" ? "근거 확인 필요" : "대조 대기", tone: "pending" };
}

export function effective(doc) {
  const extraction = structuredClone(doc.extraction);
  for (const [key, review] of Object.entries(doc.reviews || {})) {
    extraction[key] = structuredClone(review.confirmed_value);
    if (review.list_status) extraction.list_status[key] = review.list_status;
  }
  return extraction;
}

export function filteredDocuments(state) {
  const query = state.query.trim().toLocaleLowerCase();
  return state.documents.filter(doc => {
    const data = effective(doc);
    return (!query || [doc.file_name, data.product_name.value, data.supplier.company_name, ...data.ingredients.map(item => item.cas_number)].join(" ").toLocaleLowerCase().includes(query)) &&
      (!state.filters.supplier || data.supplier.company_name === state.filters.supplier) &&
      (!state.filters.language || doc.language === state.filters.language) &&
      (!state.filters.status || status(doc) === state.filters.status) &&
      (!state.filters.split || doc.split === state.filters.split);
  });
}

export function unverifiedHazard(doc, item) {
  if (doc.reviews.hazard_statements?.resolved && doc.reviews.hazard_statements.confirmed_value.some(value => value.code === item.code && value.text === item.text)) return false;
  if (doc.rule_results?.hazard_statements?.review_status !== "SOURCE_CHECK_REQUIRED") return false;
  const text = doc.rule_results.hazard_statements.source_text || "";
  return !text.includes(item.text) || Boolean(item.code && !text.includes(item.code));
}

export function applyReview(state, id, key, value, extras = {}) {
  const doc = state.documents.find(item => item.id === id);
  if (!doc) return;
  doc.reviews[key] = { confirmed_value: structuredClone(value), confirmed_at: new Date().toISOString(), ...extras };
  if (!doc.confirmed_fields.includes(key)) doc.confirmed_fields.push(key);
  state.dirtyDocuments.add(id);
}

export function safePdfUrl(value) {
  try {
    const url = new URL(value, location.href);
    return ["http:", "https:", "blob:"].includes(url.protocol) ? url.href : "";
  } catch { return ""; }
}

export function download(content, name, type) {
  const url = URL.createObjectURL(new Blob([content], { type }));
  const link = document.createElement("a");
  link.href = url;
  link.download = name;
  link.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

export function downloadDocuments(documents) {
  const cell = value => {
    let text = String(value ?? "");
    if (/^[=+@\-\t\r]/.test(text)) text = "'" + text;
    return '"' + text.replaceAll('"', '""') + '"';
  };
  const rows = [["문서명", "제품명", "공급자", "CAS 번호", "언어", "상태", "검토 진행", "최근 수정일", "담당자"],
    ...documents.map(doc => {
      const data = effective(doc);
      return [doc.file_name, data.product_name.value, data.supplier.company_name, data.ingredients.map(item => item.cas_number).join("; "), doc.language, status(doc), count(doc) + " / 5", doc.updated_at, doc.owner];
    })];
  download("\uFEFF" + rows.map(row => row.map(cell).join(",")).join("\r\n"), "msds-documents.csv", "text/csv;charset=utf-8");
}

export function validateList(key, value, sourceStatus) {
  if (!Array.isArray(value)) throw new Error('JSON 배열 형태로 입력해 주세요.');
  if ((sourceStatus === '기재') !== (value.length > 0)) throw new Error('기재 상태에는 항목이 필요하며, 자료없음·해당없음은 빈 배열이어야 합니다.');
  const schemas = { ingredients: ['chemical_name', 'cas_number', 'ke_number', 'content', 'is_substitute_data'], ghs_classification: ['hazard_class', 'category'], hazard_statements: ['code', 'text'] };
  for (const item of value) {
    const keys = schemas[key];
    if (!item || typeof item !== 'object' || Array.isArray(item) || Object.keys(item).length !== keys.length || keys.some(field => !(field in item))) throw new Error(`각 항목에 ${keys.join(', ')} 키를 정확히 유지해 주세요.`);
    for (const [field, value] of Object.entries(item)) {
      if (field === 'is_substitute_data') { if (typeof value !== 'boolean') throw new Error('is_substitute_data는 true 또는 false여야 합니다.'); }
      else if (value !== null && typeof value !== 'string') throw new Error(`${field}는 문자열 또는 null이어야 합니다.`);
    }
    const required = key === 'ingredients' ? 'chemical_name' : key === 'ghs_classification' ? 'hazard_class' : 'text';
    if (typeof item[required] !== 'string' || !item[required].trim()) throw new Error(`${required}를 입력해 주세요.`);
    if (item.cas_number !== undefined && item.cas_number !== null) {
      const match = /^(\d{2,7})-(\d{2})-(\d)$/.exec(item.cas_number);
      if (!match || [...(match[1] + match[2])].reverse().reduce((sum, digit, i) => sum + Number(digit) * (i + 1), 0) % 10 !== Number(match[3])) throw new Error('CAS 번호의 형식 또는 검증숫자가 올바르지 않습니다.');
    }
    if (item.is_substitute_data && item.cas_number !== null) throw new Error('영업비밀 성분의 CAS 번호는 null이어야 합니다.');
    if (item.ke_number != null && !/^KE-\d{5}$/.test(item.ke_number)) throw new Error('KE 번호는 KE-00000 형식이어야 합니다.');
    if (item.code != null && !/^H\d{3}[A-Za-z]{0,2}(\+H\d{3}[A-Za-z]{0,2})*$/.test(item.code)) throw new Error('H코드 형식을 확인해 주세요.');
    if (item.category != null && !/^구분 \d[A-C]?$/.test(item.category) && !['액화가스', '압축가스', '냉동액화가스', '용해가스'].includes(item.category)) throw new Error('구분은 구분 3, 구분 1A 또는 가스 상태명으로 입력해 주세요.');
  }
}

// 2항 분류 검증(app/rules/mixture) 결과의 화면 표기
export const MIXTURE_RESULT = { MATCH: "계산과 같음", BORDERLINE: "범위에 따라 다름", INSUFFICIENT: "근거 부족", DOC_WEAKER: "계산과 다름", DOC_STRONGER: "계산과 다름" };
export const MIXTURE_SOURCE = { kosha: "한국산업안전보건공단", keco: "한국환경공단" };
export const mixtureMismatch = check => (check?.items || []).filter(item => item.result === "DOC_WEAKER" || item.result === "DOC_STRONGER");
export const mixtureCalc = item => {
  const [low, high] = [item.calc_min || "분류 안 됨", item.calc_max || "분류 안 됨"];
  return low === high ? low : `${low} ~ ${high}`;
};

// ---- 추출 작업(API 모드)
export const isActiveJob = job => job.status === "queued" || job.status === "running";

// 방금 전까지 진행 중이었는데 새 목록에서는 아닌 작업 → 결과를 가져올 작업 번호
export function endedJobIds(before, after) {
  const active = new Set(after.filter(isActiveJob).map(job => job.id));
  return before.filter(job => isActiveJob(job) && !active.has(job.id)).map(job => job.id);
}

export function jobStatus(job) {
  if (job.status === "failed") return { label: "추출 실패", tone: "warning", detail: job.error?.message || "처리 중 오류가 났습니다." };
  if (job.status === "running") return { label: "추출 중", tone: "neutral", detail: job.attempt > 1 ? "다시 시도하고 있습니다." : "모델이 문서를 읽고 있습니다." };
  const order = job.ahead ? `앞에 ${job.ahead}건 있습니다.` : "다음 차례입니다.";
  return { label: "대기", tone: "neutral", detail: job.error ? `${job.error.message} 한 번 더 시도합니다.` : order };
}

// 대기 중인 작업이 있는데 바로 처리할 수 없는 까닭
export function workerNotice(jobs, worker) {
  if (!jobs.some(isActiveJob)) return "";
  return { off: "추출 워커가 꺼져 있습니다. 워커를 켜면 접수한 순서대로 처리합니다.",
    loading: "워커가 모델을 올리고 있습니다. 준비되면 접수한 순서대로 처리합니다.",
    unknown: "작업 큐(Redis)에 연결할 수 없습니다. 접수한 문서는 보관돼 있고, 연결되면 처리합니다." }[worker] || "";
}
