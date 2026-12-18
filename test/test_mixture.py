"""
2항 분류 검증(app/rules/mixture/) 회귀 테스트 — 고시 기준값의 경계, 함유량 범위, 모르는 성분, 자료 차이.

  python3 test/test_mixture.py -v
"""
import importlib.util
import json
import random
import sys
import tempfile
import unittest
from decimal import Decimal as D
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.rules.engine import run_rules  # noqa: E402
from app.rules.mixture import mixture_check, rules, verify as verify_fn  # noqa: E402
from app.rules.mixture.rules import Part  # noqa: E402
from app.rules.mixture.verify import category_number, compare, content_bounds, hazard_keys, is_nameless  # noqa: E402
from app.rules.tables.loader import load_substance_ghs  # noqa: E402
from core.repair import repair_output  # noqa: E402
from core.schema import check_schema  # noqa: E402

SKIN, EYE, SENS = "피부 부식성/피부 자극성", "심한 눈 손상성/눈 자극성", "피부 과민성"
# 시험용 성분표: 실제 물질이 아니라 구분 조합만 흉내 낸다
TABLE = {
    "1-00-1": {"kosha": [(SKIN, "구분1")]},
    "1-00-2": {"kosha": [(SKIN, "구분2"), (EYE, "구분2")]},
    "1-00-3": {"kosha": [(SENS, "구분1(1A/1B)")]},
    "1-00-4": {"kosha": [("인화성 액체", "구분2")]},                       # 분류는 있지만 세 항목에는 없음
    "1-00-5": {"kosha": [(SKIN, "구분2")], "keco": [("피부 부식성/자극성", "1B")]},  # 자료끼리 다름
    "1-00-6": {"kosha": [("인화성 액체", "구분2")], "keco": [(SENS, "1")]},   # 한 자료에만 있음
    "1-00-7": {"kosha": [(SKIN, "구분1"), (EYE, "구분1")]},
}
TABLE = {c: {s: {"fetched_at": "2026-12-19", "classes": v} for s, v in e.items()} for c, e in TABLE.items()}


def ing(cas, content, name="성분"):
    return {"chemical_name": name, "cas_number": cas, "ke_number": None, "content": content, "is_substitute_data": cas is None}


def run(ingredients, ghs=()):
    label = {"ingredients": ingredients, "ghs_classification": [{"hazard_class": h, "category": c} for h, c in ghs]}
    with mock.patch("app.rules.mixture.verify.load_substance_ghs", return_value=TABLE):
        out = verify_fn(label)
    return out, {i["hazard"]: i for i in out["items"]}


class RegulationThresholds(unittest.TestCase):
    """고시 별표 1의 기준값 바로 아래 · 같은 값"""

    def check(self, fn, cases, non_additive=False):
        for parts, expected in cases:
            with self.subTest(parts=parts):
                self.assertEqual(fn(parts, non_additive), expected)

    def test_skin_additive(self):
        one, two = lambda a: Part(D(a), skin=1), lambda a: Part(D(a), skin=2)
        self.check(rules.skin, [([one("5")], 1), ([one("4.9")], 2), ([one("2.5"), one("2.5")], 1), ([one("1")], 2), ([one("0.9")], None),
                                ([two("10")], 2), ([two("9.9")], None), ([two("5"), two("5")], 2),
                                ([one("0.5"), two("5")], 2), ([one("0.5"), two("4.9")], None), ([], None)])

    def test_eye_additive(self):
        one, two = lambda a: Part(D(a), eye=1), lambda a: Part(D(a), eye=2)
        self.check(rules.eye, [([one("3")], 1), ([one("2.9")], 2), ([one("1")], 2), ([one("0.9")], None),
                               ([two("10")], 2), ([two("9.9")], None), ([one("0.5"), two("5")], 2), ([one("0.5"), two("4.9")], None)])

    def test_eye_counts_skin_corrosives_once(self):
        self.assertEqual(rules.eye([Part(D("3"), skin=1)], False), 1)
        self.assertEqual(rules.eye([Part(D("2"), skin=1, eye=1)], False), 2)      # 두 번 세면 4%로 구분 1이 된다
        self.assertIsNone(rules.eye([Part(D("0.95"), skin=1, eye=2)], False))     # 9.5 — 구분 2로도 세면 10.45가 된다

    def test_non_additive(self):
        self.check(rules.skin, [([Part(D("1"), skin=1)], 1), ([Part(D("0.9"), skin=1)], None),
                                ([Part(D("3"), skin=2)], 2), ([Part(D("2.9"), skin=2)], None)], True)
        self.check(rules.eye, [([Part(D("1"), eye=1)], 1), ([Part(D("3"), eye=2)], 2), ([Part(D("2.9"), eye=2)], None)], True)

    def test_sensitisation_is_not_summed(self):
        p = lambda a, limit: Part(D(a), sens_limit=D(limit))  # noqa: E731
        self.check(rules.skin_sensitisation, [([p("1", "1")], 1), ([p("0.9", "1")], None), ([p("0.6", "1"), p("0.6", "1")], None),
                                              ([p("0.1", "0.1")], 1), ([p("0.09", "0.1")], None)])


class ContentBounds(unittest.TestCase):
    def test_notations(self):
        for text, lo, hi, is_open in (("5~10", 5, 10, False), (">=5-<10", 5, 10, True), ("≥5–<10", 5, 10, True), ("5이상~10미만", 5, 10, True),
                                      ("5 ∼ 10 %", 5, 10, False), ("<1", 0, 1, True), ("≤1", 0, 1, False), ("<=1", 0, 1, False),
                                      ("1 이하", 0, 1, False), ("≥90", 90, 100, False), ("7", 7, 7, False), ("0.1~<0.3", "0.1", "0.3", True)):
            with self.subTest(text=text):
                a, b, read = content_bounds(text)
                self.assertTrue(read)
                self.assertEqual(a, D(str(lo)))
                self.assertEqual(b < D(str(hi)), is_open)
                self.assertAlmostEqual(b, D(str(hi)), places=6)

    def test_unreadable_is_full_range(self):
        for text in (None, "", "잔량", "1~2~3"):
            self.assertEqual(content_bounds(text), (D(0), D(100), False))

    def test_below_limit_is_not_at_limit(self):
        """"10% 미만"은 10% 이상 기준에 걸리지 않는다(가산 방식만 본 최소 판정의 상한 쪽)."""
        _, hi, _ = content_bounds(">=5-<10")
        self.assertIsNone(rules.skin([Part(hi, skin=2)], False))
        self.assertEqual(rules.skin([Part(content_bounds("5~10")[1], skin=2)], False), 2)


class Names(unittest.TestCase):
    def test_hazard_keys(self):
        for name, keys in ((SKIN, {"skin"}), ("피부 부식성/자극성", {"skin"}), ("Skin corrosion / irritation", {"skin"}),
                           ("심한 눈 손상 또는 자극성 물질", {"eye"}), ("피부 감작", {"sens"}), ("호흡기 과민성", set()),
                           ("호흡기 또는 피부 과민성", {"sens?"}), ("피부/눈 자극", {"skin", "eye"}),
                           ("특정표적장기 독성(1회 노출)", set()), ("금속부식성 물질", set()), (None, set())):
            with self.subTest(name=name):
                self.assertEqual(hazard_keys(name), keys)

    def test_category_number(self):
        for text, n in (("구분 1", 1), ("구분2A", 2), ("1B", 1), ("구분1(1A/1B)", 1), ("Category 2", 2), (None, None), ("-", None)):
            self.assertEqual(category_number(text), n)


class Compare(unittest.TestCase):
    def test_five_results(self):
        for args, expected in (((None, 2, 2, 2), "DOC_WEAKER"), ((2, 1, 1, 1), "DOC_WEAKER"), ((1, None, 2, 2), "DOC_STRONGER"),
                               ((2, 2, 2, 2), "MATCH"), ((None, None, None, None), "MATCH"),
                               ((2, None, 2, 2), "BORDERLINE"), ((None, None, 2, 1), "BORDERLINE"),
                               ((None, None, None, 1), "INSUFFICIENT"), ((1, None, 2, 1), "INSUFFICIENT")):
            with self.subTest(args=args):
                self.assertEqual(compare(*args), expected)


class Verify(unittest.TestCase):
    def test_missing_classification_is_flagged(self):
        _, items = run([ing("1-00-2", "20~30"), ing("1-00-4", "70~80")])
        self.assertEqual(items[SKIN]["result"], "DOC_WEAKER")
        self.assertEqual((items[SKIN]["document"], items[SKIN]["calc_min"]), (None, "구분 2"))
        self.assertEqual(items[SKIN]["ingredients"][0]["category"], {"kosha": "구분 2"})

    def test_match_and_stronger(self):
        parts = [ing("1-00-2", "20~30"), ing("1-00-4", "70~80")]
        _, items = run(parts, [("피부 부식성/자극성", "구분 2"), (EYE, "구분 1"), (SENS, "구분 1")])
        self.assertEqual([items[h]["result"] for h in (SKIN, EYE, SENS)], ["MATCH", "DOC_STRONGER", "DOC_STRONGER"])

    def test_unknown_ingredient_is_not_harmless(self):
        out, items = run([ing("1-00-4", "90"), ing(None, "10", "영업비밀"), ing("9-99-9", "1")])
        self.assertEqual({i["result"] for i in items.values()}, {"INSUFFICIENT"})
        self.assertEqual([u["reason"] for u in out["unknown_ingredients"]], ["CAS 없음", "성분표에 분류 없음"])

    def test_tiny_unknown_ingredient_changes_nothing(self):
        _, items = run([ing("1-00-4", "90"), ing(None, "0.05")])
        self.assertEqual({i["result"] for i in items.values()}, {"MATCH"})

    def test_water_is_the_only_exception(self):
        _, items = run([ing("1-00-4", "50"), ing("7732-18-5", "50", "물")])
        self.assertEqual({i["result"] for i in items.values()}, {"MATCH"})

    def test_content_range_gives_borderline(self):
        _, items = run([ing("1-00-2", "5~15"), ing("1-00-4", "85~95")])
        self.assertEqual((items[SKIN]["result"], items[SKIN]["calc_min"], items[SKIN]["calc_max"]), ("BORDERLINE", None, "구분 2"))

    def test_sources_disagree(self):
        _, items = run([ing("1-00-5", "20"), ing("1-00-4", "80")], [(SKIN, "구분 2")])
        self.assertEqual((items[SKIN]["result"], items[SKIN]["calc_min"], items[SKIN]["calc_max"]), ("BORDERLINE", "구분 2", "구분 1"))
        _, items = run([ing("1-00-6", "20"), ing("1-00-4", "80")])
        self.assertEqual((items[SENS]["calc_min"], items[SENS]["calc_max"]), (None, "구분 1"))

    def test_sensitiser_subcategory_unknown(self):
        """1A인지 모르면 0.1~1%는 결과가 갈린다."""
        for content, low, high in (("1", "구분 1", "구분 1"), ("0.5", None, "구분 1"), ("0.05", None, None)):
            _, items = run([ing("1-00-3", content), ing("1-00-4", "99")])
            self.assertEqual((items[SENS]["calc_min"], items[SENS]["calc_max"]), (low, high))

    def test_skin_corrosive_shown_as_eye_evidence(self):
        _, items = run([ing("1-00-1", "5"), ing("1-00-4", "95")])
        self.assertEqual((items[EYE]["calc_min"], items[EYE]["ingredients"][0]["category"]), ("구분 1", {"kosha": "피부 구분 1"}))

    def test_not_applicable(self):
        for parts, word in (([ing("1-00-1", "100")], "1개"), ([], "없음")):
            out, items = run(parts)
            self.assertFalse(out["applicable"])
            self.assertIn(word, out["reason"])
            self.assertEqual(items, {})

    def test_unreadable_document_side_is_not_compared(self):
        parts = [ing("1-00-2", "20"), ing("1-00-3", "80")]
        _, items = run(parts, [(SKIN, None), ("호흡기 또는 피부 과민성", "구분 1")])
        self.assertEqual((items[SKIN]["result"], items[SENS]["result"]), ("INSUFFICIENT", "INSUFFICIENT"))

    def test_class_without_name_is_not_read_as_absent(self):
        """모델이 분류명 자리에 구분만 넣은 출력 — 계산상 분류가 나오면 표시를 유지하고, 안 나오면 "일치"라고 하지 않는다."""
        _, items = run([ing("1-00-2", "20"), ing("1-00-4", "80")], [("구분2", None), (EYE, "구분 2")])
        self.assertEqual([items[h]["result"] for h in (SKIN, EYE, SENS)], ["DOC_WEAKER", "MATCH", "INSUFFICIENT"])
        self.assertIn("분류명 없이", items[SKIN]["message"])
        for name, expected in (("구분2", True), ("Category 2A", True), (None, True), ("Eye Irrit.", False), ("발암성", False)):
            self.assertEqual(is_nameless(name), expected)

    def test_more_hazard_never_lowers_result(self):
        """함유량을 늘리거나 성분을 모르게 되면 판정이 약해지지 않는다."""
        rnd, sev = random.Random(42), lambda v: 0 if v is None else 10 - int(v[-1])  # noqa: E731
        pool = list(TABLE)
        for _ in range(500):
            parts = [ing(rnd.choice(pool), str(rnd.choice([0.05, 0.1, 0.9, 1, 2.9, 3, 4.9, 5, 9, 10, 30]))) for _ in range(rnd.randint(2, 5))]
            _, base = run(parts)
            k = rnd.randrange(len(parts))
            _, more = run([{**p, "content": str(float(p["content"]) + 5)} if n == k else p for n, p in enumerate(parts)])
            _, hidden = run([{**p, "cas_number": None} if n == k else p for n, p in enumerate(parts)])
            for h in base:
                self.assertLessEqual(sev(base[h]["calc_min"]), sev(base[h]["calc_max"]))
                self.assertLessEqual(sev(base[h]["calc_min"]), sev(more[h]["calc_min"]))
                self.assertLessEqual(sev(base[h]["calc_max"]), sev(more[h]["calc_max"]))
                self.assertLessEqual(sev(base[h]["calc_max"]), sev(hidden[h]["calc_max"]))
                self.assertGreaterEqual(sev(base[h]["calc_min"]), sev(hidden[h]["calc_min"]))


class RealTable(unittest.TestCase):
    def test_every_target_row_is_readable(self):
        """계산하는 항목의 행은 모두 구분을 읽을 수 있고, 자료 이름이 붙어 있다."""
        table = load_substance_ghs()
        self.assertGreater(len(table), 0)
        for cas, entry in table.items():
            for source, info in entry.items():
                self.assertIn(source, {"kosha", "keco"})
                self.assertRegex(info["fetched_at"], r"^\d{4}-\d{2}-\d{2}$")
                for hazard, category in info["classes"]:
                    if hazard_keys(hazard):
                        self.assertIn(category_number(category), (1, 2), (cas, hazard, category))

    def test_result_is_json_and_input_untouched(self):
        label = json.loads((ROOT / "test/fixtures/labels/KR-KUMHO-002.json").read_text(encoding="utf-8"))
        before = json.dumps(label, ensure_ascii=False)
        json.dumps(mixture_check(label), ensure_ascii=False)
        self.assertEqual(json.dumps(label, ensure_ascii=False), before)

    def test_review_status_is_not_affected(self):
        """Rule Engine 결과에는 검증 결과가 섞이지 않는다."""
        label = json.loads((ROOT / "test/fixtures/labels/KR-KUMHO-002.json").read_text(encoding="utf-8"))
        self.assertNotIn("mixture_check", run_rules(label, None, "x"))

    def test_failure_is_recorded_not_raised(self):
        out = mixture_check({"ingredients": [{}, {}]})
        self.assertFalse(out["applicable"])
        self.assertIn("계산 실패", out["reason"])


class Serving(unittest.TestCase):
    """run_pdf · ingest · 저장된 결과 화면이 같은 출력에 같은 mixture_check를 내는지(PDF 추출과 모델은 흉내 낸다)."""
    DOC = "KR-KUMHO-002"

    def setUp(self):
        if importlib.util.find_spec("pdfplumber") is None:  # PDF를 읽지 않는 시험이라 없어도 된다
            patch = mock.patch.dict(sys.modules, {"pdfplumber": mock.MagicMock()})
            patch.start()
            self.addCleanup(patch.stop)
        self.label = json.loads((ROOT / f"test/fixtures/labels/{self.DOC}.json").read_text(encoding="utf-8"))
        self.label["ingredients"].append(ing("7732-18-5", "1", "물"))  # 예시 문서는 단일 물질이라 혼합물로 만든다
        self.assertTrue(check_schema(self.label)[0])
        self.text = (ROOT / f"test/fixtures/text/{self.DOC}.txt").read_text(encoding="utf-8")
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.pdf = self.tmp / "a.pdf"
        self.pdf.write_bytes(b"%PDF-fake")

    def broken_elsewhere(self):
        """성분 · 분류와 상관없는 칸(KE 번호)의 형식 오류로 스키마를 어긴 출력"""
        label = json.loads(json.dumps(self.label))
        label["ingredients"][0]["ke_number"] = "2010-3-4223"
        self.assertFalse(check_schema(label)[0])
        return label

    def run_pdf(self, raw):
        from app import pipeline_run
        from app.db import connect
        db = self.tmp / "t.sqlite"
        with mock.patch.object(pipeline_run, "get_text", return_value=(self.text, None)), \
                mock.patch.object(pipeline_run, "predict", return_value=raw):
            doc_id, export, reason = pipeline_run.run_pdf(self.pdf, "mock", self.DOC, db, self.tmp / "out")
        self.assertIsNone(reason)
        conn = connect(db)
        self.addCleanup(conn.close)
        saved = json.loads(conn.execute("SELECT rule_json FROM msds_documents WHERE id = ?", (doc_id,)).fetchone()[0])
        self.assertEqual(json.loads(Path(export).read_text(encoding="utf-8"))["review"], saved)
        return saved

    def expected(self, label):
        return json.loads(json.dumps(mixture_check(repair_output(label, self.text)[0])))

    def test_saved_without_changing_status(self):
        saved = self.run_pdf(json.dumps(self.label, ensure_ascii=False))
        self.assertEqual(saved["mixture_check"], self.expected(self.label))
        self.assertEqual(saved["review_status"], run_rules(self.label, self.text, self.DOC)["review_status"])

    def test_schema_invalid_output_is_still_checked(self):
        label = self.broken_elsewhere()
        saved = self.run_pdf(json.dumps(label, ensure_ascii=False))
        self.assertEqual((saved["review_status"], saved["reason_code"]), ("SCHEMA_ERROR", "SCHEMA_INVALID"))
        self.assertTrue(saved["mixture_check"]["applicable"])
        self.assertEqual(saved["mixture_check"], self.expected(label))

    def test_unparsable_output_has_no_check(self):
        self.assertNotIn("mixture_check", self.run_pdf("깨진 JSON"))

    @unittest.skipUnless(importlib.util.find_spec("fastapi"), "fastapi 없음")
    def test_api_matches_run_pdf(self):
        from app import main
        from app.db import connect, init_db
        conn = connect(self.tmp / "api.sqlite")
        self.addCleanup(conn.close)
        init_db(conn)
        for label in (self.label, self.broken_elsewhere()):
            raw = json.dumps(label, ensure_ascii=False)
            with mock.patch.object(main, "META", self.tmp / "meta"), mock.patch.object(main, "_pdf_pages", return_value=None):
                doc_id, shown = main.ingest(conn, self.pdf, "qlora", raw, self.text, self.DOC, {})
                doc, _ = main.to_document(conn, conn.execute("SELECT * FROM msds_documents WHERE id = ?", (doc_id,)).fetchone())
            self.assertTrue(shown)
            self.assertEqual(doc["mixture_check"], self.run_pdf(raw)["mixture_check"])
            self.assertEqual(doc["mixture_check"], self.expected(label))


if __name__ == "__main__":
    unittest.main()
