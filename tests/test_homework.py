# -*- coding: utf-8 -*-
"""作业自动答题（api/homework.py + homework_cli.py）单元测试。

覆盖：
- 作业列表解析（JSON 多种形状、HTML 列表页兜底、去重、字段缺失）
- 提交返回解析（JSON true/false、纯文本、登录失效、HTTP 错误）
- 覆盖率 → pyFlag 决策矩阵
- 协议层（列表端点回退、详情解析、提交表单与 Referer）
- 编排层（题库作答、随机兜底、只保存/提交、作业筛选与上限）
"""
import copy
import json
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from api.homework import (  # noqa: E402
    DEFAULT_HOMEWORK_OPTIONS,
    HomeworkClient,
    HomeworkItem,
    HomeworkPlanner,
    HomeworkRunner,
    STATUS_UNDONE,
    WORK_SUBMIT_URL,
    build_homework_summary,
    build_form_payload,
    parse_submit_response,
    parse_work_list,
)


# ---------------------------------------------------------------- fixtures
LIST_JSON = {
    "data": [
        {"workid": "1001", "workname": "第一章 绪论 作业", "courseid": "c1",
         "classid": "k1", "status": "未交", "endtime": "2026-12-31 23:59"},
        {"workid": "1002", "workname": "第二章 作业", "courseid": "c1",
         "classid": "k1", "status": "已交", "endtime": "2026-12-20 23:59"},
    ]
}

LIST_NESTED = {"data": {"list": [{"workId": 2001, "workName": "嵌套作业"}]}}

LIST_HTML = """
<html><body><div class="ulDiv">
  <div class="titTxt"><a href="/mooc-ans/work/doHomeWorkNew?courseId=c1&workId=3001&enc=abc">第三章作业</a></div>
  <div class="statusTxt">未交 截止时间：2026-12-25 23:59</div>
</div></body></html>
"""

DETAIL_HTML = """
<html><body><form id="form1" action="/mooc-ans/work/addStudentWorkNewWeb">
  <input type="hidden" name="pyFlag" value="">
  <input type="hidden" name="courseId" value="c1">
  <input type="hidden" name="classId" value="k1">
  <input type="hidden" name="workId" value="1001">
  <div class="singleQuesId" data="9001">
    <div class="TiMu" data="0">
      <div class="Zy_TItle"><div class="clearfix"><i>1</i><div class="fl">计算机网络中，用于可靠传输的协议是？</div></div></div>
      <ul>
        <li><label><input type="radio" name="answer9001"><a>A、UDP</a></label></li>
        <li><label><input type="radio" name="answer9001"><a>B、TCP</a></label></li>
      </ul>
    </div>
  </div>
  <div class="singleQuesId" data="9002">
    <div class="TiMu" data="2">
      <div class="Zy_TItle"><div class="clearfix"><i>2</i><div class="fl">请填写协议名：____ 与 ____</div></div></div>
    </div>
  </div>
</form></body></html>
"""


class FakeResponse:
    def __init__(self, text="", status_code=200, payload=None):
        self.text = text
        self.status_code = status_code
        self._payload = payload

    def json(self):
        if self._payload is not None:
            return self._payload
        return json.loads(self.text)


class FakeSession:
    """按 URL 关键字路由响应，并记录调用。"""

    def __init__(self, routes):
        self.routes = routes
        self.calls = []

    def _pick(self, url):
        for keyword, response in self.routes:
            if keyword in url:
                return response
        return FakeResponse("not found", 404)

    def get(self, url, params=None, timeout=None, **kwargs):
        self.calls.append(("GET", url, params))
        return self._pick(url)

    def post(self, url, data=None, headers=None, timeout=None, **kwargs):
        self.calls.append(("POST", url, dict(data or {}), dict(headers or {})))
        return self._pick(url)


def make_questions():
    return {
        "pyFlag": "",
        "courseId": "c1",
        "questions": [
            {"id": "9001", "title": "单选题", "options": "A、UDP\nB、TCP", "type": "single",
             "answerField": {"answer9001": "", "answertype9001": "0"}},
            {"id": "9002", "title": "填空题", "options": "", "type": "completion",
             "answerField": {"answer9002": "", "answertype9002": "2"},
             "tiankongsize9002": "2"},
        ],
    }


class FakeTiku:
    DISABLE = False

    def __init__(self, answers):
        self.answers = answers
        self.calls = 0

    def query_all(self, questions, query_delay=0.0):
        self.calls += 1
        return list(self.answers)


class FakeClient:
    def __init__(self, questions=None, submit_result=None, detail_error=None, items=None):
        self._questions = questions if questions is not None else make_questions()
        self._submit_result = submit_result or {"ok": True, "message": "ok", "status_code": 200}
        self._detail_error = detail_error
        self.items = items or []
        self.submitted = []
        self.fetched = []

    def list_all(self, courses, delay=0.2):
        return [(courses[0] if courses else {}, item) for item in self.items]

    def fetch_detail(self, item):
        self.fetched.append(item.work_id)
        if self._detail_error:
            raise self._detail_error
        return copy.deepcopy(self._questions)

    def submit(self, item, questions):
        self.submitted.append((item.work_id, questions.get("pyFlag"), copy.deepcopy(questions)))
        return dict(self._submit_result)


# ---------------------------------------------------------------- 解析
class ParseWorkListTests(unittest.TestCase):
    def test_flat_json(self):
        items = parse_work_list(LIST_JSON, {"courseId": "c1", "clazzId": "k1"})
        self.assertEqual([item.work_id for item in items], ["1001", "1002"])
        self.assertEqual(items[0].title, "第一章 绪论 作业")
        self.assertEqual(items[0].status, "未交")
        self.assertEqual(items[0].deadline, "2026-12-31 23:59")
        self.assertEqual(items[0].course_id, "c1")

    def test_nested_json_and_camel_case(self):
        items = parse_work_list(LIST_NESTED)
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0].work_id, "2001")
        self.assertEqual(items[0].title, "嵌套作业")

    def test_html_list_fallback(self):
        items = parse_work_list(LIST_HTML, {"courseId": "c1", "clazzId": "k1"})
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0].work_id, "3001")
        self.assertEqual(items[0].title, "第三章作业")
        self.assertEqual(items[0].status, "未交")
        self.assertEqual(items[0].deadline, "2026-12-25 23:59")
        self.assertEqual(items[0].source, "html")

    def test_html_wrapper_and_duplicates(self):
        payload = {"__html__": LIST_HTML}
        items = parse_work_list(payload)
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0].work_id, "3001")

    def test_invalid_payloads(self):
        self.assertEqual(parse_work_list(None), [])
        self.assertEqual(parse_work_list(""), [])
        self.assertEqual(parse_work_list({"data": []}), [])
        self.assertEqual(parse_work_list({"data": [{"workid": "not-a-number"}]}), [])

    def test_undone_detection(self):
        self.assertTrue(HomeworkItem(work_id="1", status="未交").is_undone())
        self.assertTrue(HomeworkItem(work_id="1", status="").is_undone())
        self.assertFalse(HomeworkItem(work_id="1", status="已交").is_undone())
        self.assertFalse(HomeworkItem(work_id="1", status="已批阅").is_undone())

    def test_summary_projection(self):
        items = parse_work_list(LIST_JSON)
        summary = build_homework_summary(items, {"c1": {"title": "大学计算机"}})
        self.assertEqual(summary[0]["course_name"], "大学计算机")
        self.assertTrue(summary[0]["undone"])
        self.assertFalse(summary[1]["undone"])


class ParseSubmitResponseTests(unittest.TestCase):
    def test_json_true(self):
        ok, message = parse_submit_response('{"status": true, "msg": "提交成功"}')
        self.assertTrue(ok)
        self.assertEqual(message, "提交成功")

    def test_json_false(self):
        ok, message = parse_submit_response('{"status": false, "msg": "答案不能为空"}')
        self.assertFalse(ok)
        self.assertEqual(message, "答案不能为空")

    def test_string_flag(self):
        ok, _ = parse_submit_response('{"status": "true"}')
        self.assertTrue(ok)

    def test_plain_text(self):
        self.assertTrue(parse_submit_response("success")[0])
        self.assertFalse(parse_submit_response("error: duplicate submit")[0])

    def test_login_expired(self):
        ok, message = parse_submit_response(
            '<html><script>location.href="https://passport2.chaoxing.com/login"</script></html>')
        self.assertFalse(ok)
        self.assertIn("登录", message)

    def test_http_error_and_empty(self):
        self.assertFalse(parse_submit_response("", 500)[0])
        self.assertFalse(parse_submit_response("", 200)[0])


# ---------------------------------------------------------------- 决策
class PlannerTests(unittest.TestCase):
    def test_decide_py_flag_matrix(self):
        self.assertEqual(HomeworkPlanner.decide_py_flag(0.95, 0.9, True), "")
        self.assertEqual(HomeworkPlanner.decide_py_flag(0.5, 0.9, True), "1")
        self.assertEqual(HomeworkPlanner.decide_py_flag(0.95, 0.9, False), "1")
        self.assertEqual(HomeworkPlanner.decide_py_flag(0.0, 0.0, True), "")

    def test_normalize_options_types(self):
        merged = HomeworkPlanner.normalize_options({
            "submit": "true", "cover_rate": "0.5", "max_works": "3",
            "delay": "0", "random_fill": "on", "unknown": "x",
        })
        self.assertIs(merged["submit"], True)
        self.assertAlmostEqual(merged["cover_rate"], 0.5)
        self.assertEqual(merged["max_works"], 3)
        self.assertIs(merged["random_fill"], True)
        self.assertNotIn("unknown", merged)

    def test_defaults_are_safe(self):
        options = HomeworkPlanner.normalize_options(None)
        self.assertEqual(options["submit"], False)
        self.assertEqual(options, DEFAULT_HOMEWORK_OPTIONS)


# ---------------------------------------------------------------- 协议层
class ClientTests(unittest.TestCase):
    def test_list_falls_back_to_second_endpoint(self):
        session = FakeSession([
            ("getAllWork", FakeResponse("<html>无作业</html>")),
            ("stu-work", FakeResponse(json.dumps(LIST_JSON, ensure_ascii=False))),
        ])
        items = HomeworkClient(session=session).list_for_course({"courseId": "c1", "clazzId": "k1"})
        self.assertEqual([item.work_id for item in items], ["1001", "1002"])
        self.assertEqual(len(session.calls), 2)

    def test_list_returns_empty_when_all_endpoints_fail(self):
        session = FakeSession([("chaoxing", FakeResponse("oops", 500))])
        self.assertEqual(HomeworkClient(session=session).list_for_course({"courseId": "c1"}), [])

    def test_fetch_detail_parses_questions(self):
        session = FakeSession([("api/work", FakeResponse(DETAIL_HTML))])
        client = HomeworkClient(session=session)
        item = HomeworkItem(work_id="1001", course_id="c1", class_id="k1")
        questions = client.fetch_detail(item)
        self.assertEqual(len(questions["questions"]), 2)
        self.assertEqual(questions["questions"][0]["type"], "single")
        self.assertEqual(questions["questions"][1]["type"], "completion")

    def test_fetch_detail_login_expired_raises(self):
        session = FakeSession([("api/work", FakeResponse(
            '<html><script src="https://passport2.chaoxing.com/x"></script></html>'))])
        with self.assertRaises(PermissionError):
            HomeworkClient(session=session).fetch_detail(HomeworkItem(work_id="1"))

    def test_submit_builds_payload_and_referer(self):
        session = FakeSession([("addStudentWorkNewWeb", FakeResponse('{"status": true}'))])
        client = HomeworkClient(session=session)
        questions = make_questions()
        questions["questions"][0]["answerField"]["answer9001"] = "B"
        questions["pyFlag"] = ""

        result = client.submit(HomeworkItem(work_id="1001", course_id="c1", class_id="k1"), questions)

        self.assertTrue(result["ok"])
        method, url, payload, headers = session.calls[-1]
        self.assertEqual(method, "POST")
        self.assertEqual(url, WORK_SUBMIT_URL)
        self.assertEqual(payload["answer9001"], "B")
        self.assertEqual(payload["pyFlag"], "")
        self.assertIn("doHomeWorkNew", headers["Referer"])

    def test_form_payload_save_only_clears_unmatched_answers(self):
        questions = make_questions()
        questions["pyFlag"] = "1"
        questions["questions"][0]["answerField"]["answer9001"] = "B"
        questions["questions"][0]["answerSource9001"] = "empty"
        payload = build_form_payload(questions)
        self.assertEqual(payload["answer9001"], "")

        questions["questions"][0]["answerSource9001"] = "cover"
        payload = build_form_payload(questions)
        self.assertEqual(payload["answer9001"], "B")


# ---------------------------------------------------------------- 编排层
class RunnerTests(unittest.TestCase):
    def make_runner(self, **kwargs):
        options = {"submit": True, "cover_rate": 0.5, "delay": 0, "max_works": 10}
        options.update(kwargs)
        tiku = FakeTiku(["B", "UDP#TCP"])
        client = FakeClient()
        return HomeworkRunner(tiku=tiku, client=client, options=options), client, tiku

    def test_answer_one_fills_answers_and_submits(self):
        runner, client, tiku = self.make_runner()
        outcome = runner.answer_one(HomeworkItem(work_id="1001", title="作业一"))

        self.assertTrue(outcome["ok"])
        self.assertEqual(outcome["total"], 2)
        self.assertEqual(outcome["hit"], 2)
        self.assertAlmostEqual(outcome["cover_rate"], 1.0)
        self.assertEqual(outcome["py_flag"], "")
        self.assertTrue(outcome["submitted"])
        self.assertEqual(tiku.calls, 1)

        work_id, py_flag, questions = client.submitted[0]
        self.assertEqual(work_id, "1001")
        self.assertEqual(py_flag, "")
        self.assertEqual(questions["questions"][0]["answerField"]["answer9001"], "B")
        self.assertEqual(questions["questions"][1]["answerField"]["answer9002"], "UDP#TCP")
        self.assertEqual(questions["questions"][0]["answerSource9001"], "cover")

    def test_answer_one_save_only_when_submit_disabled(self):
        runner, client, _ = self.make_runner(submit=False)
        outcome = runner.answer_one(HomeworkItem(work_id="1001"))
        self.assertTrue(outcome["ok"])
        self.assertEqual(outcome["py_flag"], "1")
        self.assertFalse(outcome["submitted"])
        self.assertEqual(client.submitted[0][1], "1")

    def test_low_coverage_saves_instead_of_submitting(self):
        runner, client, _ = self.make_runner(cover_rate=0.9)
        client._questions = make_questions()
        runner.tiku = FakeTiku(["B", None])
        outcome = runner.answer_one(HomeworkItem(work_id="1001"))
        self.assertEqual(outcome["hit"], 1)
        self.assertEqual(outcome["py_flag"], "1")
        self.assertFalse(outcome["submitted"])

    def test_random_fill_marks_random_source(self):
        runner, client, _ = self.make_runner(random_fill=True)
        runner.tiku = FakeTiku([None, None])
        outcome = runner.answer_one(HomeworkItem(work_id="1001"))
        self.assertTrue(outcome["ok"])
        questions = client.submitted[0][2]
        self.assertEqual(questions["questions"][0][f"answerSource9001"], "random")
        self.assertTrue(questions["questions"][0]["answerField"]["answer9001"])

    def test_detail_error_is_reported(self):
        runner, _, _ = self.make_runner()
        runner.client = FakeClient(detail_error=RuntimeError("boom"))
        outcome = runner.answer_one(HomeworkItem(work_id="1001"))
        self.assertFalse(outcome["ok"])
        self.assertIn("获取题目失败", outcome["error"])

    def test_submit_failure_is_reported(self):
        runner, client, _ = self.make_runner()
        client._submit_result = {"ok": False, "message": "答案不能为空", "status_code": 200}
        outcome = runner.answer_one(HomeworkItem(work_id="1001"))
        self.assertFalse(outcome["ok"])
        self.assertEqual(outcome["error"], "答案不能为空")

    def test_run_filters_undone_and_limits(self):
        items = [HomeworkItem(work_id="1", status=STATUS_UNDONE),
                 HomeworkItem(work_id="2", status="已交"),
                 HomeworkItem(work_id="3", status="未交")]
        runner, _, _ = self.make_runner(max_works=1)
        client = FakeClient(items=items)
        runner.client = client
        summary = runner.run([{"courseId": "c1"}])
        self.assertEqual(summary["total_works"], 1)
        self.assertEqual(client.fetched, ["1"])
        self.assertEqual([result["work_id"] for result in summary["results"]], ["1"])

    def test_run_respects_explicit_work_ids(self):
        items = [HomeworkItem(work_id="1", status="未交"),
                 HomeworkItem(work_id="2", status="未交")]
        runner, _, _ = self.make_runner(max_works=10)
        runner.client = FakeClient(items=items)
        summary = runner.run([{"courseId": "c1"}], work_ids=["2"])
        self.assertEqual([result["work_id"] for result in summary["results"]], ["2"])

    def test_run_aggregates_failures(self):
        items = [HomeworkItem(work_id="1", status="未交")]
        runner, _, _ = self.make_runner()
        runner.client = FakeClient(items=items, detail_error=RuntimeError("boom"))
        summary = runner.run([{"courseId": "c1"}])
        self.assertEqual(summary["failed"], 1)
        self.assertEqual(summary["succeeded"], 0)


class HtmlListAttributionTests(unittest.TestCase):
    """HTML 列表兜底：每一行必须拿到自己的状态与截止时间。"""

    HTML = """
    <html><body><table>
      <tr><td><a href="/mooc-ans/work/doHomeWorkNew?workId=101">作业一</a></td>
          <td>未交</td><td>2026-01-01 23:59</td></tr>
      <tr><td><a href="/mooc-ans/work/doHomeWorkNew?workId=102">作业二</a></td>
          <td>已交</td><td>2026-02-02 23:59</td></tr>
      <tr><td><a href="/mooc-ans/work/doHomeWorkNew?workId=103">作业三</a></td>
          <td>已批阅</td><td>2026-03-03 23:59</td></tr>
    </table></body></html>
    """

    def test_each_row_keeps_own_status_and_deadline(self):
        items = parse_work_list(self.HTML)
        self.assertEqual([item.work_id for item in items], ["101", "102", "103"])
        self.assertEqual([item.status for item in items], ["未交", "已交", "已批阅"])
        self.assertEqual(
            [item.deadline for item in items],
            ["2026-01-01 23:59", "2026-02-02 23:59", "2026-03-03 23:59"],
        )

    def test_submitted_rows_are_not_treated_as_undone(self):
        items = parse_work_list(self.HTML)
        self.assertEqual([item.is_undone() for item in items], [True, False, False])

    def test_deadline_prefers_keyword_over_first_date(self):
        """一行里同时有「发布」和「截止」时，不能取到发布时间。"""
        html = """
        <table><tr>
          <td><a href="?workId=2001">作业甲</a></td>
          <td>未交</td>
          <td>发布：2024-02-01 08:00</td>
          <td>截止：2024-03-01 23:59</td>
        </tr></table>
        """
        items = parse_work_list(html)
        self.assertEqual(items[0].deadline, "2024-03-01 23:59")

    def test_two_links_to_same_work_keep_row_context(self):
        """同一行里「作业名」和「查看详情」都指向同一 workId 时，状态/截止时间不能丢。"""
        html = """
        <table><tr>
          <td><a href="?workId=3001">作业甲</a>
              <a href="?workId=3001&from=list">查看详情</a></td>
          <td>未交</td><td>截止：2024-09-09 09:09</td>
        </tr></table>
        """
        items = parse_work_list(html)
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0].work_id, "3001")
        self.assertEqual(items[0].status, "未交")
        self.assertEqual(items[0].deadline, "2024-09-09 09:09")


class SelectTargetsTests(unittest.TestCase):
    """select_targets 是作答与解析自检共用的筛选逻辑。"""

    def make_runner(self, **options):
        base = {"submit": True, "cover_rate": 0.5, "delay": 0, "max_works": 10,
                "only_undone": True}
        base.update(options)
        items = [HomeworkItem(work_id="111", status="未交"),
                 HomeworkItem(work_id="222", status="未交"),
                 HomeworkItem(work_id="333", status="已交")]
        client = FakeClient(items=items)
        runner = HomeworkRunner(tiku=FakeTiku([]), client=client, options=base)
        return runner, client

    def test_only_undone_filter(self):
        runner, _client = self.make_runner()
        selected = runner.select_targets([{"courseId": "c1"}])
        self.assertEqual([item.work_id for _course, item in selected], ["111", "222"])

    def test_include_done_when_disabled(self):
        runner, _client = self.make_runner(only_undone=False)
        selected = runner.select_targets([{"courseId": "c1"}])
        self.assertEqual([item.work_id for _course, item in selected],
                         ["111", "222", "333"])

    def test_explicit_work_ids(self):
        runner, _client = self.make_runner()
        selected = runner.select_targets([{"courseId": "c1"}], work_ids=["222"])
        self.assertEqual([item.work_id for _course, item in selected], ["222"])

    def test_explicit_work_ids_cannot_bypass_only_undone(self):
        runner, _client = self.make_runner()
        selected = runner.select_targets([{"courseId": "c1"}], work_ids=["333"])
        self.assertEqual(selected, [])

    def test_max_works_cap(self):
        runner, _client = self.make_runner(max_works=1)
        selected = runner.select_targets([{"courseId": "c1"}])
        self.assertEqual(len(selected), 1)


if __name__ == "__main__":
    unittest.main(verbosity=2)
