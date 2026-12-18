"""
공개 GHS API 조회 범위 스크립트 회귀 테스트 — 네트워크 없이 가짜 응답으로 돈다.

  python3 test/test_ghs_coverage.py -v
"""
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from scripts import check_ghs_coverage as g  # noqa: E402


def body(items, total=None, code="00"):
    return json.dumps({"header": {"resultCode": code, "resultMsg": "m"},
                       "body": {"items": items, "totalCount": str(len(items) if total is None else total)}}).encode()


def item(cas, *classes):
    return {"casNo": cas, "hrmflnList": [{"hrmflnClsfArtclNm": a, "clsfGrd": b, "hrmDngrCd": c} for a, b, c in classes]}


def gateway(code):
    return f"<OpenAPI_ServiceResponse><errMsg>E</errMsg><returnReasonCode>{code}</returnReasonCode></OpenAPI_ServiceResponse>".encode()


def xml(items, code="00", total=None):
    rows = "".join("<item>" + "".join(f"<{k}>{v}</{k}>" for k, v in i.items()) + "</item>" for i in items)
    count = "" if total is None else f"<totalCount>{total}</totalCount>"
    return (f"<response><header><resultCode>{code}</resultCode><resultMsg>m</resultMsg></header>"
            f"<body><items>{rows}</items>{count}</body></response>").encode()


def section2(b02, b0406="", b0404=""):
    return [{"msdsItemCode": c, "itemDetail": t} for c, t in (("B02", b02), ("B0404", b0404), ("B0406", b0406))]


class KecoTest(unittest.TestCase):
    def look(self, get):
        return g.lookup_keco("64-17-5", get, wait=0)

    def test_exact_cas_only(self):
        got = self.look(lambda u, p: body([item("164-17-5"), item("64-17-5")]))
        self.assertEqual([i["casNo"] for i in got], ["64-17-5"])

    def test_reads_all_pages(self):
        pages = {1: body([item("1-11-1")], 2), 2: body([item("64-17-5")], 2)}
        self.assertEqual(len(self.look(lambda u, p: pages[p["pageNo"]])), 1)

    def test_empty_is_missing(self):
        self.assertEqual(g.status_of("keco", self.look(lambda u, p: body([]))), g.MISSING)
        self.assertEqual(g.parse_response(body([], code="03")), ([], 0))

    def test_retry_then_ok(self):
        answers = [gateway("04"), body([item("64-17-5")])]
        self.assertEqual(len(self.look(lambda u, p: answers.pop(0))), 1)

    def test_errors_are_not_missing(self):
        for code, kind in (("30", g.FatalApiError), ("22", g.FatalApiError), ("12", g.ApiError), ("04", g.ApiError)):
            with self.subTest(code), self.assertRaises(kind):
                self.look(lambda u, p: gateway(code))
        with self.assertRaises(g.FatalApiError):
            g.parse_response(body([], code="97"))
        for bad in (b'{"header": {"resultCode": "00"}, "body": {}}', b"<html><body>", b"<html><body/></html>", b"oops"):
            with self.subTest(bad), self.assertRaises(g.ApiError):
                g.parse_response(bad)

    def test_read(self):
        one = {"casNo": "64-17-5", "sfsgwd": "위험", "mfctrCn": "-",
               "hrmflnList": {"hrmflnClsfArtclNm": "인화성 액체", "clsfGrd": "2", "hrmDngrCd": "H225"}}
        got = g.read_keco([one])
        self.assertEqual((got["classes"], got["h_codes"], got["signal"], got["m_factor"]), (["인화성 액체 : 2"], ["H225"], ["위험"], []))
        self.assertEqual(g._as_list({"item": [1, 2]}), [1, 2])
        self.assertEqual(g._as_list(""), [])


class KoshaTest(unittest.TestCase):
    def look(self, detail, listed=None):
        listed = listed or [{"casNo": "64-17-5", "chemId": "001"}]
        return g.lookup_kosha("64-17-5", lambda u, p: xml(listed, total=len(listed)) if u.endswith("List001") else detail(p), wait=0)

    def test_reads_section2_of_exact_match(self):
        asked = []
        got = self.look(lambda p: asked.append(p["chemId"]) or xml(section2("인화성 액체 : 구분2")),
                        [{"casNo": "164-17-5", "chemId": "009"}, {"casNo": "64-17-5", "chemId": "001"}])
        self.assertEqual(asked, ["001"])
        self.assertEqual(g.status_of("kosha", got), g.FOUND)

    def test_read(self):
        got = g.read_kosha([{"section2": section2("피부 과민성 : 구분1(1A/1B)|고압가스 : 액화가스",
                                                  "H317 : 알레르기|H302+H312 : 유해함|H361 : 의심됨(H000 아님)", "위험")}])
        self.assertEqual(got["classes"], ["피부 과민성 : 구분1(1A/1B)", "고압가스 : 액화가스"])
        self.assertEqual(got["h_codes"], ["H317", "H302+H312", "H361"])
        self.assertEqual((got["signal"], got["note"]), (["위험"], []))

    def test_no_data_text_is_not_a_class(self):
        got = self.look(lambda p: xml(section2("자료없음", "자료없음", "자료없음")))
        self.assertEqual(g.status_of("kosha", got), g.NO_CLASS)
        self.assertEqual((g.read_kosha(got)["note"], g.read_kosha(got)["signal"]), (["자료없음"], []))

    def test_missing_and_errors(self):
        self.assertEqual(g.status_of("kosha", g.lookup_kosha("64-17-5", lambda u, p: xml([], total=0), wait=0)), g.MISSING)
        with self.assertRaises(g.ApiError):
            self.look(lambda p: xml([]))  # 2항 상세가 비면 "분류 없음"이 아니라 실패
        with self.assertRaises(g.FatalApiError):
            self.look(lambda p: gateway("22"))


class ReportTest(unittest.TestCase):
    def test_counts(self):
        ing = lambda *cas: [{"name": f"n{c}", "cas": c} for c in cas]  # noqa: E731
        docs = [{"doc_id": "A", "split": "train", "has_ghs": True, "ingredients": ing("64-17-5", "67-64-1")},
                {"doc_id": "B", "split": "val", "has_ghs": False, "ingredients": ing("64-17-5", "7732-18-5", None)},
                {"doc_id": "C", "split": "val", "has_ghs": True, "ingredients": ing("7732-18-5")}]
        info = g.collect_cas(docs)
        x, dates = ("인화성 액체", "2", "H225"), {"keco": "d", "kosha": "d"}
        none = [{"section2": section2("자료없음")}]
        results = {"keco": {"64-17-5": [item("64-17-5", x)], "67-64-1": [item("67-64-1")], "7732-18-5": []},
                   "kosha": {"64-17-5": none, "67-64-1": [{"section2": section2("인화성 액체 : 구분2")}], "7732-18-5": none}}
        errors = {"keco": {}, "kosha": {}}
        text, status = g.build_report(docs, info, results, errors, dates)
        self.assertEqual((status["keco"]["7732-18-5"], status["kosha"]["7732-18-5"]), (g.MISSING, g.NO_CLASS))
        self.assertIn("| 모든 성분의 분류를 찾음 | 0/2 (0%) | 0/2 (0%) | 1/2 (50%) |", text)
        self.assertIn("| 모든 성분의 분류를 찾음 | 0/1 (0%) | 0/1 (0%) | 1/1 (100%) |", text)
        self.assertIn("| CAS 없는 성분이 있음 | 1/2 (50%) | 1/2 (50%) | 1/2 (50%) |", text)
        self.assertNotIn("확정이 아니다", text)
        del results["kosha"]["7732-18-5"]
        errors["kosha"]["7732-18-5"] = "HTTP 500"
        text, status = g.build_report(docs, info, results, errors, dates)
        self.assertEqual(status["kosha"]["7732-18-5"], g.FAILED)
        self.assertIn("확정이 아니다", text)
        with tempfile.TemporaryDirectory() as t:
            g.write_csv(Path(t) / "o.csv", info, results, errors, status)
            self.assertEqual(len((Path(t) / "o.csv").read_text(encoding="utf-8").splitlines()), 1 + 3 * 2)

    def test_merge_status(self):
        self.assertEqual(g.merge_status([g.FAILED, g.FOUND]), g.FOUND)
        self.assertEqual(g.merge_status([g.MISSING, g.FAILED]), g.FAILED)
        self.assertEqual(g.merge_status([g.MISSING, g.NO_CLASS]), g.NO_CLASS)


class InputTest(unittest.TestCase):
    def test_only_train_val(self):
        with tempfile.TemporaryDirectory() as t:
            t = Path(t)
            (t / "s.csv").write_text("doc_id,split\nA,train\nB,val\nC,val_en\nD,test\n", encoding="utf-8")
            for d in "ABCD":
                (t / f"{d}.json").write_text(json.dumps({"ghs_classification": [], "ingredients": [
                    {"chemical_name": d, "cas_number": "64 - 17 - 5"}]}), encoding="utf-8")
            docs = g.load_docs(t / "s.csv", t)
        self.assertEqual([d["doc_id"] for d in docs], ["A", "B"])
        self.assertEqual(list(g.collect_cas(docs)), ["64-17-5"])

    def test_key_from_env_file(self):
        with tempfile.TemporaryDirectory() as t, mock.patch.dict(os.environ):
            os.environ.pop(g.KEY_NAME, None)
            f = Path(t) / ".env"
            f.write_text(f'# 주석\n{g.KEY_NAME}="a%2Bb%3D%3D"\n', encoding="utf-8")
            self.assertEqual(g.read_key(f), "a+b==")
            self.assertEqual(g.read_key(Path(t) / "none"), "")


if __name__ == "__main__":
    unittest.main()
