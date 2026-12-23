import test from 'node:test';
import assert from 'node:assert/strict';
import { canConfirmMatched, casLabel, endedJobIds, evidencePage, fieldState, filteredDocuments, firstToReview, jobStatus, mixtureCalc, mixtureMismatch, reviewReasons, status, validateList, warningCount, workerNotice } from './model.js';

test('근거 없는 OK는 대조 완료로 표시하거나 일괄 확정하지 않는다', () => {
  const rule = { review_status: 'OK', source_text: '  ' };
  const doc = { rule_results: { product_name: rule }, confirmed_fields: [], reviews: {} };
  assert.equal(canConfirmMatched(doc, 'product_name'), false);
  assert.equal(fieldState(doc, 'product_name'), 'check');
});

test('근거가 있는 OK 항목은 ‘원문에서 찾음’으로 표시하고 일괄 확정할 수 있다', () => {
  const rule = { review_status: 'OK', source_text: '제품명: 테스트' };
  const doc = { rule_results: { product_name: rule }, confirmed_fields: [], reviews: {} };
  assert.equal(canConfirmMatched(doc, 'product_name'), true);
  assert.equal(fieldState(doc, 'product_name'), 'ok');
  assert.equal(canConfirmMatched({ ...doc, pending_extraction: true }, 'product_name'), false);
  assert.equal(canConfirmMatched({ ...doc, confirmed_fields: ['product_name'] }, 'product_name'), false);
});

test('검토 필요 항목은 원문 근거가 있어도 일괄 확정하지 않는다', () => {
  for (const status of ['REVIEW_REQUIRED', 'SOURCE_CHECK_REQUIRED', 'SCHEMA_ERROR']) {
    const rule = { review_status: status, source_text: '일부 근거' };
    const doc = { rule_results: { ingredients: rule }, confirmed_fields: [] };
    assert.equal(canConfirmMatched(doc, 'ingredients'), false);
    assert.equal(fieldState(doc, 'ingredients'), 'warn');
  }
});

test('항목 제목 줄만 있는 근거(값 없음)는 통과로 표시하거나 일괄 확정하지 않는다', () => {
  const rule = { review_status: 'OK', source_text: '가. 유해성·위험성 분류\n나. 예방조치 문구', source_kind: 'section' };
  const doc = { rule_results: { ghs_classification: rule }, confirmed_fields: [], reviews: {} };
  assert.equal(canConfirmMatched(doc, 'ghs_classification'), false);
  assert.equal(fieldState(doc, 'ghs_classification'), 'check');
});

test('검사 결과 없음과 담당자 확정을 구분한다', () => {
  assert.equal(fieldState({ confirmed_fields: [] }, 'signal_word'), 'check');
  assert.equal(fieldState({ confirmed_fields: ['signal_word'] }, 'signal_word'), 'done');
});

test('2항 분류 검증은 참고 정보라서 확정 가능 여부를 바꾸지 않는다', () => {
  const rule = { review_status: 'OK', source_text: '인화성 액체 : 구분 3' };
  const check = { items: [{ result: 'DOC_WEAKER', calc_min: '구분 2', calc_max: '구분 1' }, { result: 'INSUFFICIENT', calc_min: null, calc_max: '구분 1' }, { result: 'MATCH', calc_min: null, calc_max: null }] };
  assert.equal(canConfirmMatched({ rule_results: { ghs_classification: rule }, mixture_check: check, confirmed_fields: [], reviews: {} }, 'ghs_classification'), true);
  assert.equal(mixtureMismatch(check).length, 1);
  assert.deepEqual(check.items.map(mixtureCalc), ['구분 2 ~ 구분 1', '분류 안 됨 ~ 구분 1', '분류 안 됨']);
  assert.deepEqual(mixtureMismatch(undefined), []);
});

test('진행 중이던 작업이 목록에서 빠지거나 실패하면 끝난 것으로 본다', () => {
  const job = (id, status) => ({ id, status });
  const before = [job('a', 'running'), job('b', 'queued'), job('c', 'queued'), job('d', 'failed')];
  assert.deepEqual(endedJobIds(before, [job('b', 'running'), job('c', 'failed'), job('d', 'failed'), job('e', 'queued')]), ['a', 'c']);
  assert.deepEqual(endedJobIds([], [job('a', 'queued')]), []);
});

test('작업 상태와 바로 처리할 수 없는 까닭을 보여 준다', () => {
  const error = { message: '추출 시간이 초과됐습니다.' };
  assert.equal(jobStatus({ status: 'queued', ahead: 2 }).detail, '앞에 2건 있습니다.');
  assert.match(jobStatus({ status: 'queued', ahead: 0, error }).detail, /한 번 더 시도/);
  assert.deepEqual(jobStatus({ status: 'failed', error }), { label: '추출 실패', tone: 'warning', detail: error.message });
  const queued = [{ id: 'a', status: 'queued' }];
  assert.match(workerNotice(queued, 'off'), /꺼져/);
  assert.equal(workerNotice(queued, 'ready'), '');
  assert.equal(workerNotice([{ id: 'a', status: 'failed' }], 'off'), '');
});

const OK = { review_status: 'OK', source_text: '근거', page: 1 };
const sample = (changes = {}) => ({
  id: 'd', file_name: 'a.pdf', language: '한국어', reviews: {}, confirmed_fields: [],
  extraction: {
    product_name: { value: '제품', source_status: '기재' }, signal_word: { value: '경고', source_status: '기재' }, supplier: { company_name: '회사' },
    ingredients: [{ chemical_name: '물', cas_number: null, ke_number: null, content: '10', is_substitute_data: false }],
    ghs_classification: [{ hazard_class: '인화성 액체', category: '구분 3' }], hazard_statements: [{ code: 'H226', text: '인화성 액체 및 증기' }],
    list_status: { ingredients: '기재', ghs_classification: '기재', hazard_statements: '기재' },
  },
  rule_results: { product_name: OK, ingredients: OK, ghs_classification: OK, signal_word: OK, hazard_statements: OK }, ...changes,
});

test('기재인데 목록이 비면 확인 필요로 보고 일괄 확정하지 않는다', () => {
  const doc = sample();
  doc.extraction.ghs_classification = [];
  assert.equal(fieldState(doc, 'ghs_classification'), 'warn');
  assert.equal(canConfirmMatched(doc, 'ghs_classification'), false);
  assert.match(reviewReasons(doc, 'ghs_classification')[0], /추출된 값이 없습니다/);
  doc.extraction.list_status.ghs_classification = '해당없음';
  assert.equal(fieldState(doc, 'ghs_classification'), 'ok');
  assert.deepEqual(reviewReasons(doc, 'ghs_classification'), []);
});

test('확인 필요 항목을 먼저 열고 그 근거 쪽으로 이동한다', () => {
  const doc = sample();
  assert.equal(firstToReview(doc), 'product_name');
  doc.rule_results = { ...doc.rule_results, hazard_statements: { review_status: 'REVIEW_REQUIRED', page: 2 } };
  assert.equal(firstToReview(doc), 'hazard_statements');
  assert.equal(evidencePage(doc, 'hazard_statements'), 2);
  doc.reviews.hazard_statements = { evidence: { page: 4 } };
  assert.equal(evidencePage(doc, 'hazard_statements'), 4);
  assert.equal(evidencePage(undefined, 'hazard_statements'), 1);
});

test('문서 상태는 확인할 일이 남았는지를 나타내고 필터와 같은 값을 쓴다', () => {
  const doc = sample();
  assert.equal(status(doc), '검토 전');
  assert.equal(status({ ...doc, confirmed_fields: ['product_name'] }), '검토 중');
  const warned = sample({ rule_results: { ...doc.rule_results, ingredients: { review_status: 'REVIEW_REQUIRED' } } });
  assert.equal(status(warned), '확인 필요');
  assert.equal(warningCount(warned), 1);
  assert.equal(status({ ...warned, confirmed_fields: ['ingredients'] }), '검토 중');
  assert.equal(status({ ...warned, confirmed_fields: Object.keys(doc.rule_results) }), '검토 완료');
  assert.equal(status({ ...doc, pending_extraction: true }), '추출 대기');
  const state = { documents: [doc, { ...warned, id: 'w' }], query: '', filters: { supplier: '', language: '', status: '확인 필요', split: '' } };
  assert.deepEqual(filteredDocuments(state).map(item => item.id), ['w']);
});

test('스키마 오류 문구를 몇 번째 항목의 무엇인지로 풀어 쓴다', () => {
  const doc = sample();
  const other = '원문에 있는 CAS 71-43-2이(가) 성분 목록에 없습니다.';
  doc.rule_results = {
    ingredients: { review_status: 'REVIEW_REQUIRED', messages: ["ingredients.3.ke_number: Value error, KE 번호 형식 오류: 'KE-2010-3-4223'", other] },
    ghs_classification: { review_status: 'REVIEW_REQUIRED', messages: ["ghs_classification.8.category: Value error, category는 '구분 N' 형식이어야 함: '해당없음'"] },
  };
  assert.deepEqual(reviewReasons(doc, 'ingredients'), ['4번째 성분의 KE 번호 형식을 확인하세요: KE-2010-3-4223', other]);
  assert.deepEqual(reviewReasons(doc, 'ghs_classification'), ['9번째 분류의 구분 형식을 확인하세요: 해당없음']);
});

test('CAS 빈칸은 확정 전에는 추출 안 됨, 확정 뒤에는 없음으로 표시한다', () => {
  const item = { cas_number: null, is_substitute_data: false };
  assert.equal(casLabel(sample(), item), '추출 안 됨');
  assert.equal(casLabel(sample({ confirmed_fields: ['ingredients'] }), item), '없음');
  assert.equal(casLabel(sample(), { ...item, is_substitute_data: true }), '영업비밀');
  assert.equal(casLabel(sample(), { ...item, cas_number: '7732-18-5' }), '7732-18-5');
});

test('표에서 고친 목록의 오류를 행 번호로 알려 준다', () => {
  const row = { chemical_name: '물', cas_number: '7732-18-5', ke_number: null, content: '10', is_substitute_data: false };
  assert.doesNotThrow(() => validateList('ingredients', [row], '기재'));
  assert.throws(() => validateList('ingredients', [row, { ...row, chemical_name: null }], '기재'), /2번째 행의 성분명/);
  assert.throws(() => validateList('ingredients', [row, { ...row, cas_number: '7732-18-4' }], '기재'), /2번째 행의 CAS/);
  assert.throws(() => validateList('ingredients', [], '기재'), /하나 이상/);
  assert.throws(() => validateList('ingredients', [row], '자료없음'), /모두 삭제/);
});
