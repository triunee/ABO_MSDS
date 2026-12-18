import test from 'node:test';
import assert from 'node:assert/strict';
import { canConfirmMatched, endedJobIds, jobStatus, reviewBadge, mixtureCalc, mixtureMismatch, workerNotice } from './model.js';

test('근거 없는 OK는 대조 완료로 표시하거나 일괄 확정하지 않는다', () => {
  const rule = { review_status: 'OK', source_text: '  ' };
  const doc = { rule_results: { product_name: rule }, confirmed_fields: [], reviews: {} };
  assert.equal(canConfirmMatched(doc, 'product_name'), false);
  assert.deepEqual(reviewBadge(rule), { label: '근거 확인 필요', tone: 'pending' });
});

test('근거가 있는 OK 항목은 원문일치로 표시하고 일괄 확정할 수 있다', () => {
  const rule = { review_status: 'OK', source_text: '제품명: 테스트' };
  const doc = { rule_results: { product_name: rule }, confirmed_fields: [], reviews: {} };
  assert.equal(canConfirmMatched(doc, 'product_name'), true);
  assert.equal(reviewBadge(rule).label, '원문일치');
  assert.equal(canConfirmMatched({ ...doc, pending_extraction: true }, 'product_name'), false);
  assert.equal(canConfirmMatched({ ...doc, confirmed_fields: ['product_name'] }, 'product_name'), false);
});

test('검토 필요 항목은 원문 근거가 있어도 일괄 확정하지 않는다', () => {
  for (const status of ['REVIEW_REQUIRED', 'SOURCE_CHECK_REQUIRED', 'SCHEMA_ERROR']) {
    const rule = { review_status: status, source_text: '일부 근거' };
    assert.equal(canConfirmMatched({ rule_results: { ingredients: rule }, confirmed_fields: [] }, 'ingredients'), false);
    assert.equal(reviewBadge(rule).tone, 'warning');
  }
});

test('항목 제목 줄만 있는 근거(값 없음)는 통과로 표시하거나 일괄 확정하지 않는다', () => {
  const rule = { review_status: 'OK', source_text: '가. 유해성·위험성 분류\n나. 예방조치 문구', source_kind: 'section' };
  const doc = { rule_results: { ghs_classification: rule }, confirmed_fields: [], reviews: {} };
  assert.equal(canConfirmMatched(doc, 'ghs_classification'), false);
  assert.equal(reviewBadge(rule).label, '근거 확인 필요');
});

test('검사 결과 없음과 담당자 확정을 구분한다', () => {
  assert.equal(reviewBadge(undefined).label, '대조 대기');
  assert.equal(reviewBadge(undefined, true).label, '담당자 확인');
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
