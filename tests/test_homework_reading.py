# -*- coding: utf-8 -*-
"""作业里的阅读理解题：小题展开、覆盖率按小题算、父题按 item_id 聚合提交。

背景（review 反馈）：阅读父题只有 ``children``、没有 ``title``，直接把父题丢给
``query_all()`` 会 ``KeyError: 'title'``，随后整批答案被清空，还会用空答案写一次
「仅保存」，把平台上的草稿覆盖掉。
"""
import json
import os
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from api.base import build_work_submit_form  # noqa: E402
from api.decode import decode_questions_info  # noqa: E402
from api.homework import HomeworkRunner  # noqa: E402

SINGLE = """
<div class="singleQuesId" data="41">
  <div class="TiMu" data="0"><div class="Zy_TItle">Which word matches?</div></div>
  <ul><li>A Alpha</li><li>B Beta</li></ul>
</div>
"""

CHOICES = "<li>A Apples, pears</li><li>B Banana</li><li>C Citrus fruit</li>"


def reading_item(code, suffix, body="", stem="Example question"):
    return f"""
    <div class="readCompreHensionItem">
      <div class="clear"><i class="index">1</i><div class="clearfix">{stem}</div></div>
      <ul itemid="item-{suffix}" data="40-dom-{suffix}" qtype="{code}">{body}</ul>
    </div>
    """


def reading_form(*items):
    return f"""
    <form id="form1" action="/mooc-ans/work/addStudentWorkNewWeb">
      <input type="hidden" name="pyFlag" value="">
      {SINGLE}
      <div class="singleQuesId" data="40">
        <div class="TiMu" data="15">
          <div class="Zy_TItle"><p>First paragraph.</p><p>Second paragraph.</p></div>
          <input name="answer40">
          <input name="answertype40" value="15">
          <div class="readComprehensionQues" data="40">{''.join(items)}</div>
        </div>
      </div>
    </form>
    """


class _FakeClient:
    def __init__(self, detail):
        self.detail = detail
        self.submitted = []

    def list_all(self, courses, delay=0.0):
        from api.homework import HomeworkItem

        return [(courses[0], HomeworkItem(work_id="7001", title="阅读作业", status="未交"))]

    def fetch_detail(self, _item):
        return self.detail

    def submit(self, _item, questions):
        self.submitted.append(questions)
        return {"ok": True, "message": ""}


class _FakeTiku:
    DISABLE = False
    true_list = []
    false_list = []

    def __init__(self, answers=None, error=None):
        self.answers = answers
        self.error = error
        self.queried = []

    def query_all(self, questions):
        self.queried.append([q.get("id") for q in questions])
        if self.error is not None:
            raise self.error
        return list(self.answers or [])


class _Item:
    work_id = "7001"
    title = "阅读作业"


READING_HTML = reading_form(
    reading_item("0", "a", CHOICES, stem="Select one."),
    reading_item("1", "b", CHOICES, stem="Select two."),
)


class HomeworkReadingTests(unittest.TestCase):
    def make(self, answers=None, error=None, submit=False):
        detail = decode_questions_info(READING_HTML)
        client = _FakeClient(detail)
        tiku = _FakeTiku(answers, error)
        runner = HomeworkRunner(tiku=tiku, client=client,
                                options={"submit": submit, "delay": 0})
        return runner, client, tiku, detail

    def test_decode_expands_children_and_keeps_parent(self):
        detail = decode_questions_info(READING_HTML)
        types = [q["type"] for q in detail["questions"]]
        self.assertEqual(types, ["single", "reading"])
        reading = detail["questions"][1]
        self.assertEqual(reading["id"], "40")
        self.assertEqual([child["item_id"] for child in reading["children"]],
                         ["item-a", "item-b"])
        # 小题带着原文上下文，能独立查题库
        self.assertIn("First paragraph.", reading["children"][0]["title"])
        self.assertIn("Select one.", reading["children"][0]["title"])

    def test_only_children_are_queried_never_the_parent(self):
        runner, _client, tiku, detail = self.make(answers=["Alpha", "Banana", "Banana\nCitrus fruit"])
        runner._fill_questions(detail)
        self.assertEqual(tiku.queried, [["41", "40-dom-a", "40-dom-b"]])

    def test_coverage_counts_children(self):
        runner, _client, _tiku, detail = self.make(answers=["Alpha", "Banana", "Banana\nCitrus fruit"])
        hit, total = runner._fill_questions(detail)
        self.assertEqual((hit, total), (3, 3))

    def test_parent_answer_is_packed_by_item_id(self):
        runner, client, _tiku, _detail = self.make(answers=["Alpha", "Banana", "Banana\nCitrus fruit"])
        result = runner.answer_one(_Item(), submit=False)
        self.assertTrue(result["ok"], result)
        payload = build_work_submit_form(client.submitted[0])
        packed = json.loads(payload["answer40"])
        self.assertIsInstance(packed, list)
        items = packed[0]
        self.assertEqual(set(items), {"item-a", "item-b"})
        self.assertEqual(items["item-a"]["type"], 0)
        self.assertEqual(items["item-a"]["answer"], "B")
        self.assertEqual(items["item-b"]["type"], 1)
        self.assertEqual(items["item-b"]["answer"], "BC")

    def test_query_failure_writes_nothing(self):
        runner, client, _tiku, _detail = self.make(error=KeyError("title"))
        result = runner.answer_one(_Item(), submit=True)
        self.assertFalse(result["ok"])
        self.assertIn("题库查询失败", result["error"])
        self.assertEqual(client.submitted, [], "查询失败时不得写任何答卷")

    def test_zero_hits_write_nothing(self):
        runner, client, _tiku, _detail = self.make(answers=[None, None, None])
        result = runner.answer_one(_Item(), submit=True)
        self.assertFalse(result["ok"])
        self.assertIn("没有命中", result["error"])
        self.assertEqual(client.submitted, [])

    def test_missing_reading_child_forces_save_only(self):
        # 第二个小题缺答：仍要保存，但不得自动正式提交
        runner, client, _tiku, _detail = self.make(answers=["Alpha", None, "Banana\nCitrus fruit"])
        result = runner.answer_one(_Item(), submit=True)
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["py_flag"], "1")
        self.assertFalse(result["submitted"])
        self.assertEqual(result["missing_reading"], 1)

    def test_random_fill_cannot_write_empty_reading_draft(self):
        """random_fill 对阅读小题不生效：整份作业只有阅读小题时，全空也不能写卷。"""
        # 去掉普通单选，只留阅读题组 → 可作答项全是阅读小题
        detail = decode_questions_info(READING_HTML.replace(SINGLE, ""))
        client = _FakeClient(detail)
        runner = HomeworkRunner(tiku=_FakeTiku([None, None]), client=client,
                                options={"submit": True, "delay": 0, "random_fill": True})
        result = runner.answer_one(_Item(), submit=True)
        self.assertFalse(result["ok"])
        self.assertIn("没有命中", result["error"])
        self.assertEqual(client.submitted, [])

    def test_read_only_review_is_not_answered(self):
        detail = {"questions": [], "read_only_review": True}
        client = _FakeClient(detail)
        runner = HomeworkRunner(tiku=_FakeTiku([]), client=client,
                                options={"submit": True, "delay": 0})
        result = runner.answer_one(_Item(), submit=True)
        self.assertFalse(result["ok"])
        self.assertEqual(client.submitted, [])

    def test_unsupported_grouped_structure_is_not_answered(self):
        detail = {"questions": [{"id": "40", "type": "grouped"}]}
        client = _FakeClient(detail)
        runner = HomeworkRunner(tiku=_FakeTiku([]), client=client,
                                options={"submit": True, "delay": 0})
        result = runner.answer_one(_Item(), submit=True)
        self.assertFalse(result["ok"])
        self.assertIn("grouped", result["error"])
        self.assertEqual(client.submitted, [])

    def test_summary_aggregates_reading_stats(self):
        runner, _client, _tiku, _detail = self.make(answers=["Alpha", "Banana\nCitrus fruit"])
        summary = runner.run([{"courseId": "c1", "title": "课程"}])
        self.assertEqual(summary["reading_questions"], 1)
        self.assertEqual(summary["reading_children"], 2)
        self.assertEqual(summary["succeeded"], 1)


if __name__ == "__main__":
    unittest.main(verbosity=2)
