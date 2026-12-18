import { MIXTURE_RESULT, MIXTURE_SOURCE, mixtureCalc, mixtureMismatch } from "./model.js";

// 3항 성분으로 계산한 분류(app/rules/mixture). 참고 정보라서 검토 상태 · 확정 가능 여부를 바꾸지 않는다.
export function MixtureHint({ check }) {
  const n = mixtureMismatch(check).length;
  return n ? <><span aria-hidden="true">·</span><span className="mixture-hint">성분 계산과 다른 항목 {n}개(참고)</span></> : null;
}

const categories = item => Object.entries(item.category).filter(([, value]) => value).map(([source, value]) => `${MIXTURE_SOURCE[source] || source} ${value}`).join(", ");
const ingredient = item => `${item.name || item.cas || "이름 없는 성분"}${item.content ? ` ${item.content}%` : ""}`;

export function MixtureCheck({ check, edited }) {
  if (!check) return null;
  const dates = Object.entries(check.source_dates || {}).map(([source, date]) => `${MIXTURE_SOURCE[source] || source}(${date} 조회)`);
  return <section className="mixture-check" aria-label="성분으로 계산한 분류">
    <h3>성분으로 계산한 분류 <span>참고 · 검토 상태에 반영되지 않음</span></h3>
    {edited && <p className="mixture-note">수정하기 전의 추출값으로 계산한 결과입니다.</p>}
    {!check.applicable ? <p>{check.reason}</p> : <>
      <div className="mixture-scroll"><table><thead><tr><th>항목</th><th>2항</th><th>계산</th><th>비교</th></tr></thead><tbody>
        {check.items.map(item => <tr key={item.hazard}><td>{item.hazard}</td><td>{item.document || "없음"}</td><td>{mixtureCalc(item)}</td><td className={`mixture-result is-${item.result.toLowerCase()}`}>{MIXTURE_RESULT[item.result] || item.result}</td></tr>)}
      </tbody></table></div>
      {mixtureMismatch(check).map(item => <div className="mixture-detail" key={item.hazard}><b>{item.hazard}</b><p>{item.message}</p>{item.ingredients.length > 0 && <ul>{item.ingredients.map((part, i) => <li key={i}>{ingredient(part)} — {categories(part)}</li>)}</ul>}<small>{item.basis}</small></div>)}
      {check.unknown_ingredients.length > 0 && <p className="mixture-note">분류를 모르는 성분 {check.unknown_ingredients.length}개: {check.unknown_ingredients.map(ingredient).join(", ")}</p>}
      {dates.length > 0 && <p className="mixture-note">성분 분류 출처: {dates.join(" · ")}. 참고용 자료이며, 혼합물 시험 자료로 분류한 문서는 계산과 다를 수 있습니다.</p>}
    </>}
  </section>;
}
