export const ROUTES = { review: "문서 검토", documents: "문서 목록", question: "MSDS 질의", data: "데이터", compare: "실험 비교" };
export const current = state => state.documents.find(doc => doc.id === state.selectedId) || state.documents[0];
export const count = doc => doc.confirmed_fields.length;

// Rule Engine의 OK는 정답과의 일치 판정이 아니다.
// source_kind "section"은 값이 없어 항목 제목 줄만 보여 준 것이라, 값(자료없음 · 해당없음 판정)을 확인해 주는 근거가 아니다.
const hasValueEvidence = rule => Boolean(rule?.source_text?.trim()) && rule.source_kind !== "section";

export function canConfirmMatched(doc, key) {
  const rule = doc.rule_results?.[key];
  return rule?.review_status === "OK" && hasValueEvidence(rule) && !listedButEmpty(doc, key) &&
    !doc.pending_extraction && !doc.confirmed_fields.includes(key) && !doc.reviews?.[key];
}

export function effective(doc) {
  const extraction = structuredClone(doc.extraction);
  for (const [key, review] of Object.entries(doc.reviews || {})) {
    extraction[key] = structuredClone(review.confirmed_value);
    if (review.list_status) extraction.list_status[key] = review.list_status;
  }
  return extraction;
}

// ---- 필드별 검토 상태(화면 안내용). Rule Engine 판정값은 바꾸지 않는다
const FIELD_KEYS = ["product_name", "ingredients", "ghs_classification", "signal_word", "hazard_statements"];
export const FIELD_STATE = { done: "확정됨", warn: "확인 필요", check: "직접 확인", ok: "원문에서 찾음" };

// 원문에 "기재"라고 표시했는데 목록이 빈 모순
export function listedButEmpty(doc, key) {
  const review = doc.reviews?.[key];
  const value = review ? review.confirmed_value : doc.extraction?.[key];
  return Array.isArray(value) && !value.length && (review?.list_status || doc.extraction?.list_status?.[key]) === "기재";
}

export function fieldState(doc, key) {
  if (doc.confirmed_fields.includes(key)) return "done";
  const rule = doc.rule_results?.[key];
  if (listedButEmpty(doc, key) || (rule?.review_status && rule.review_status !== "OK")) return "warn";
  return rule?.review_status === "OK" && hasValueEvidence(rule) ? "ok" : "check";
}

export const warningCount = doc => FIELD_KEYS.filter(key => fieldState(doc, key) === "warn").length;

// 먼저 볼 필드: 확인 필요 → 직접 확인 → 원문에서 찾음
export function firstToReview(doc) {
  for (const wanted of ["warn", "check", "ok"]) {
    const key = FIELD_KEYS.find(field => fieldState(doc, field) === wanted);
    if (key) return key;
  }
  return FIELD_KEYS[0];
}

export const evidencePage = (doc, key) => doc?.reviews?.[key]?.evidence?.page || doc?.rule_results?.[key]?.page || 1;

export const DOCUMENT_STATUS = { "확인 필요": "warn", "검토 전": "check", "검토 중": "ok", "검토 완료": "done", "추출 대기": "check" };
export function status(doc) {
  if (doc.pending_extraction) return "추출 대기";
  if (count(doc) === 5) return "검토 완료";
  if (warningCount(doc)) return "확인 필요";
  return count(doc) ? "검토 중" : "검토 전";
}

const LIST_ITEM = { ingredients: "성분", ghs_classification: "분류", hazard_statements: "문구" };
const ITEM_PART = { chemical_name: "성분명", cas_number: "CAS 번호", ke_number: "KE 번호", content: "함유량", hazard_class: "분류명", category: "구분", code: "H코드", text: "문구" };

// 검사 사유를 화면 문구로. 스키마 오류("ingredients.3.ke_number: Value error, …: '값'")만 풀어 쓰고 나머지는 그대로 둔다
export function reviewReasons(doc, key) {
  const reasons = (doc.rule_results?.[key]?.messages || []).map(message => {
    const match = /^(\w+)\.(\d+)\.(\w+): .*?: '(.*)'$/s.exec(message);
    if (!match || !LIST_ITEM[match[1]] || !ITEM_PART[match[3]]) return message;
    return `${Number(match[2]) + 1}번째 ${LIST_ITEM[match[1]]}의 ${ITEM_PART[match[3]]} 형식을 확인하세요: ${match[4] || "빈 값"}`;
  });
  if (listedButEmpty(doc, key)) reasons.unshift("원문에 내용이 있다고 표시됐지만 추출된 값이 없습니다. 원문을 보고 값을 추가하거나 원문 상태를 바꿔 주세요.");
  return reasons;
}

// 값이 없는 CAS 칸. 원문에 없는 것인지 모델이 놓친 것인지는 담당자가 확정하기 전에는 알 수 없다
export const casLabel = (doc, item) => item.cas_number || (item.is_substitute_data ? "영업비밀" : doc.confirmed_fields.includes("ingredients") ? "없음" : "추출 안 됨");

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
  if (!Array.isArray(value)) throw new Error('목록 형태의 값이 필요합니다.');
  if ((sourceStatus === '기재') !== (value.length > 0)) throw new Error(sourceStatus === '기재' ? '원문 상태가 기재이면 항목이 하나 이상 필요합니다. 원문에 없으면 상태를 자료없음이나 해당없음으로 바꿔 주세요.' : `원문 상태가 ${sourceStatus}이면 항목을 모두 삭제해 주세요.`);
  const schemas = { ingredients: ['chemical_name', 'cas_number', 'ke_number', 'content', 'is_substitute_data'], ghs_classification: ['hazard_class', 'category'], hazard_statements: ['code', 'text'] };
  for (const item of value) {
    const keys = schemas[key];
    if (!item || typeof item !== 'object' || Array.isArray(item) || Object.keys(item).length !== keys.length || keys.some(field => !(field in item))) throw new Error(`각 항목에 ${keys.join(', ')} 키를 정확히 유지해 주세요.`);
    for (const [field, value] of Object.entries(item)) {
      if (field === 'is_substitute_data') { if (typeof value !== 'boolean') throw new Error('is_substitute_data는 true 또는 false여야 합니다.'); }
      else if (value !== null && typeof value !== 'string') throw new Error(`${field}는 문자열 또는 null이어야 합니다.`);
    }
    const required = key === 'ingredients' ? 'chemical_name' : key === 'ghs_classification' ? 'hazard_class' : 'text';
    if (typeof item[required] !== 'string' || !item[required].trim()) throw new Error(`${value.indexOf(item) + 1}번째 행의 ${ITEM_PART[required]} 칸을 입력해 주세요.`);
    if (item.cas_number !== undefined && item.cas_number !== null) {
      const match = /^(\d{2,7})-(\d{2})-(\d)$/.exec(item.cas_number);
      if (!match || [...(match[1] + match[2])].reverse().reduce((sum, digit, i) => sum + Number(digit) * (i + 1), 0) % 10 !== Number(match[3])) throw new Error(`${value.indexOf(item) + 1}번째 행의 CAS 번호 형식 또는 검증숫자가 올바르지 않습니다.`);
    }
    if (item.is_substitute_data && item.cas_number !== null) throw new Error('영업비밀 성분은 CAS 번호를 비워 두세요.');
    if (item.ke_number != null && !/^KE-\d{5}$/.test(item.ke_number)) throw new Error(`${value.indexOf(item) + 1}번째 행의 KE 번호는 KE-00000 형식이어야 합니다. 다른 번호이면 칸을 비워 두세요.`);
    if (item.code != null && !/^H\d{3}[A-Za-z]{0,2}(\+H\d{3}[A-Za-z]{0,2})*$/.test(item.code)) throw new Error(`${value.indexOf(item) + 1}번째 행의 H코드 형식을 확인해 주세요.`);
    if (item.category != null && !/^구분 \d[A-C]?$/.test(item.category) && !['액화가스', '압축가스', '냉동액화가스', '용해가스'].includes(item.category)) throw new Error(`${value.indexOf(item) + 1}번째 행의 구분은 구분 3, 구분 1A 또는 가스 상태명으로 입력해 주세요.`);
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
