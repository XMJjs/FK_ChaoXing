# -*- coding: utf-8 -*-
"""题目/选项含图片时的解析与作答行为。

学习通的图片题有两类：
1. 题干配图（图片本身不参与作答，文本仍需可匹配）；
2. 选项就是图片（选项没有文本，只能靠题库给字母答案按位置落位）。

两者混在一起时，如果不加区分，所有图片都会被归一成同一个占位串 →
相似度 100% → 必然乱选。这里锁死「宁可不算覆盖率，也不乱猜」的行为。
"""
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from api.decode import IMAGE_MARKER, decode_questions_info  # noqa: E402
from api.homework import HomeworkRunner  # noqa: E402
from api.ocs_matcher import count_image_options, match_answer  # noqa: E402
from api.vision import AI_PATHS  # noqa: E402
from tests.test_ai_vision import answer_json, fake_answer, make_ai  # noqa: E402

IMAGE_HTML = """
<html><body><form id="form1" action="/mooc-ans/work/addStudentWorkNewWeb">
  <input type="hidden" name="pyFlag" value="">
  <div class="singleQuesId" data="9101">
    <div class="TiMu" data="0">
      <div class="Zy_TItle"><div class="clearfix"><i>1</i>
        <div class="fl">下列图中，正确表示网络拓扑的是？
          <img src="https://p.ananas.chaoxing.com/star3/origin/stem-hash.png"></div>
      </div></div>
      <ul>
        <li aria-label="A、"><img src="https://p.ananas.chaoxing.com/star3/origin/a1.png"></li>
        <li aria-label="B、"><img src="https://p.ananas.chaoxing.com/star3/origin/a2.png"></li>
        <li aria-label="C、"><img src="https://p.ananas.chaoxing.com/star3/origin/a3.png"></li>
      </ul>
    </div>
  </div>
  <div class="singleQuesId" data="9102">
    <div class="TiMu" data="0">
      <div class="Zy_TItle"><div class="clearfix"><i>2</i>
        <div class="fl">下面哪个城市是首都？</div></div></div>
      <ul>
        <li aria-label="A、北京"><img src="https://p.ananas.chaoxing.com/star3/origin/bj.png"></li>
        <li aria-label="B、上海"></li>
      </ul>
    </div>
  </div>
</form></body></html>
"""


class DecodeImageTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.questions = decode_questions_info(IMAGE_HTML)
        cls.by_id = {q["id"]: q for q in cls.questions["questions"]}

    def test_stem_image_is_counted_and_kept_out_of_the_query_text(self):
        """题干里的图只记数量，不把 [图片]/URL 写进题库查询文本。"""
        q = self.by_id["9101"]
        self.assertEqual(q["images"]["stem"], 1)
        self.assertNotIn(IMAGE_MARKER, q["title"])
        self.assertNotIn("src=", q["title"])
        self.assertNotIn("<img", q["title"])
        self.assertIn("网络拓扑", q["title"])

    def test_image_only_options_keep_a_placeholder(self):
        q = self.by_id["9101"]
        self.assertEqual(q["images"]["options"], 3)
        self.assertEqual(q["images"]["stem"], 1)
        options = [line for line in q["options"].split("\n") if line.strip()]
        self.assertEqual(len(options), 3)
        for line in options:
            self.assertTrue(line.endswith(IMAGE_MARKER), line)

    def test_text_plus_image_option_keeps_both(self):
        q = self.by_id["9102"]
        self.assertEqual(q["images"]["options"], 1)
        first = [line for line in q["options"].split("\n") if line.startswith("A")][0]
        self.assertIn("北京", first)
        self.assertIn(IMAGE_MARKER, first)

    def test_counts_match_matcher_helper(self):
        q = self.by_id["9101"]
        self.assertEqual(count_image_options(q["options"]), 3)


class ImageMatchTests(unittest.TestCase):
    OPTIONS = "A、[图片]\nB、[图片]\nC、[图片]"

    def test_letter_answer_lands_on_position(self):
        self.assertEqual(match_answer("single", self.OPTIONS, "B"), "B")
        self.assertEqual(match_answer("multiple", self.OPTIONS, "AC"), "AC")
        self.assertEqual(match_answer("multiple", self.OPTIONS, "A#C"), "AC")

    def test_text_answer_is_not_guessed(self):
        """纯文本答案遇到多张图片选项：无法判断，必须返回空（不猜）。"""
        self.assertEqual(match_answer("single", self.OPTIONS, "北京"), "")
        self.assertEqual(match_answer("single", self.OPTIONS, "TCP/IP协议"), "")

    def test_single_image_option_still_matches_text(self):
        options = "A、北京\nB、[图片]"
        self.assertEqual(match_answer("single", options, "北京"), "A")

    def test_out_of_range_letter_is_ignored(self):
        self.assertEqual(match_answer("single", "A、[图片]\nB、[图片]", "D"), "")


class _FakeClient:
    def __init__(self, detail):
        self.detail = detail
        self.submitted = []

    def fetch_detail(self, item):
        return self.detail

    def submit(self, item, questions):
        self.submitted.append(questions)
        return {"ok": True, "message": ""}


class _FakeTiku:
    DISABLE = False

    def __init__(self, answers):
        self.answers = answers

    def query_all(self, questions):
        return list(self.answers)


class _Item:
    work_id = "9101"
    title = "图片题作业"


class ImageRunnerTests(unittest.TestCase):
    def make(self, answers):
        detail = decode_questions_info(IMAGE_HTML)
        client = _FakeClient(detail)
        runner = HomeworkRunner(tiku=_FakeTiku(answers), client=client,
                                options={"submit": False, "delay": 0})
        return runner, client, detail

    def test_text_answer_counts_as_skipped_image(self):
        runner, _client, _detail = self.make(["北京", "北京"])
        hit, total = runner._fill_questions(_detail)
        self.assertEqual(total, 2)
        self.assertEqual(hit, 1)          # 只有第二题（文本选项）命中
        self.assertEqual(runner.last_stats["image_questions"], 2)
        self.assertEqual(runner.last_stats["image_options"], 4)
        self.assertEqual(runner.last_stats["image_skipped"], 1)

    def test_letter_answer_fills_image_option(self):
        runner, _client, detail = self.make(["B", "A"])
        hit, total = runner._fill_questions(detail)
        self.assertEqual((hit, total), (2, 2))
        self.assertEqual(runner.last_stats["image_skipped"], 0)
        first = detail["questions"][0]
        self.assertEqual(first["answerField"]["answer9101"], "B")
        self.assertEqual(first["answerSource9101"], "cover")

    def test_answer_one_reports_image_stats(self):
        runner, client, _detail = self.make(["北京", "北京"])
        runner.options.update(random_fill=True, cover_rate=0)
        with patch("api.base.random_answer") as random_answer:
            result = runner.answer_one(_Item(), submit=True)
        random_answer.assert_not_called()
        self.assertEqual(result["image_questions"], 2)
        self.assertEqual(result["image_skipped"], 1)
        self.assertFalse(result["submitted"])
        self.assertTrue(client.submitted, "作业应被保存/提交一次")
        self.assertEqual(client.submitted[0]["pyFlag"], "1")

    def test_vision_uses_same_protocol_fallback_and_maps_letters(self):
        runner, client, _detail = self.make([])
        runner.tiku = make_ai()
        calls = []

        def handler(request):
            path = request.url.path
            calls.append(path)
            if path == "/v1/messages":
                return httpx.Response(200, json=fake_answer("anthropic", answer_json("B")))
            return httpx.Response(404)

        transport = httpx.MockTransport(handler)
        http_client = httpx.Client
        with patch("api.answer.httpx.Client", side_effect=lambda **kwargs: http_client(transport=transport)), \
                patch("api.vision._read_image", return_value=("image/png", b"fixture")):
            result = runner.answer_one(_Item(), submit=False)
        self.assertTrue(result["ok"])
        self.assertEqual(result["hit"], 2)
        self.assertEqual(client.submitted[0]["questions"][0]["answerField"]["answer9101"], "B")
        self.assertEqual(calls, [f"/v1{path}" for path in AI_PATHS.values()] + ["/v1/messages"])

    def test_all_image_protocols_failing_leave_existing_draft_untouched(self):
        runner, client, _detail = self.make([])
        runner.tiku = make_ai()
        runner.options.update(random_fill=True, cover_rate=0)
        transport = httpx.MockTransport(lambda request: httpx.Response(404))
        http_client = httpx.Client
        with patch("api.answer.httpx.Client", side_effect=lambda **kwargs: http_client(transport=transport)), \
                patch("api.vision._read_image", return_value=("image/png", b"fixture")), \
                patch("api.base.random_answer") as random_answer:
            result = runner.answer_one(_Item(), submit=True)
        random_answer.assert_not_called()
        self.assertEqual(result["image_skipped"], 2)
        self.assertFalse(result["ok"])
        self.assertFalse(client.submitted)

    def test_failed_text_ai_in_mixed_work_only_saves(self):
        runner, client, _detail = self.make(["B", None])
        runner.tiku.uses_ai = True
        runner.options.update(random_fill=True, cover_rate=0)
        question = client.detail["questions"][1]
        question.pop("content_parts")
        question["images"] = {}
        question["options"] = "A、北京\nB、上海"
        with patch("api.base.random_answer") as random_answer:
            result = runner.answer_one(_Item(), submit=True)
        random_answer.assert_not_called()
        self.assertTrue(result["ok"])
        self.assertFalse(result["submitted"])
        self.assertEqual(question["answerField"]["answer9102"], "")


if __name__ == "__main__":
    unittest.main(verbosity=2)
