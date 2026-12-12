import json
import shutil
import tempfile
import tkinter as tk
import unittest
import unittest.mock
from unittest.mock import AsyncMock, patch
from pathlib import Path

from ulearning import service
from ulearning.core.logic.config import Config
from ulearning.core.schema import (
    CoursewareChapter,
    CoursewarePage,
    CoursewareSection,
    ElementQuestion,
    ModelCourse,
    ModelTextbook,
)


ROOT = Path(__file__).resolve().parents[1]


class UlearningConfigTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="ulearning-")
        self.app_dir = Path(self.temp.name)

    def tearDown(self):
        self.temp.cleanup()

    def test_save_requires_credentials(self):
        with self.assertRaisesRegex(ValueError, "账号和密码"):
            service._run("save", self.app_dir, {"site": "ulearning", "username": "  ", "password": ""})
        with self.assertRaisesRegex(ValueError, "账号和密码"):
            service._run("save", self.app_dir, {"site": "ulearning", "username": "s1", "password": ""})

    def test_save_rejects_unknown_site(self):
        with self.assertRaisesRegex(ValueError, "站点"):
            service._run("save", self.app_dir, {"site": "other", "username": "s1", "password": "p"})

    def test_save_writes_into_app_dir_and_is_read_back(self):
        self.assertTrue(service._run(
            "save", self.app_dir, {"site": "dgut", "username": " s1 ", "password": "p"})["saved"])
        path = self.app_dir / "ucourse_data" / "ucourse_config.json"
        raw = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(raw["active_user"], "solo")
        self.assertEqual(raw["users"]["solo"]["username"], "s1")
        self.assertEqual(raw["users"]["solo"]["site"], "dgut")
        self.assertEqual(service.saved_account(self.app_dir),
                         {"site": "dgut", "username": "s1", "password": "p"})

    def test_saved_account_is_empty_without_config(self):
        self.assertEqual(service.saved_account(self.app_dir), {})
        (self.app_dir / "ucourse_data").mkdir()
        (self.app_dir / "ucourse_data" / "ucourse_config.json").write_text("{bad", encoding="utf-8")
        self.assertEqual(service.saved_account(self.app_dir), {})

    def test_account_switch_drops_stale_course_tree(self):
        config = service.load_config(self.app_dir)
        service.apply_account(config, "ulearning", "s1", "p")
        config = service.load_config(self.app_dir)
        config.users["solo"].courses = {1: {"course_id": 1, "course_name": "c", "class_id": 1,
                                            "class_user_id": 1, "textbooks": {}}}
        service.apply_account(config, "ulearning", "s1", "p")
        self.assertEqual(len(service.load_config(self.app_dir).users["solo"].courses), 1)
        config = service.load_config(self.app_dir)
        service.apply_account(config, "ulearning", "s2", "p")
        self.assertEqual(service.load_config(self.app_dir).users["solo"].courses, {})

    def test_config_save_honours_config_path(self):
        path = self.app_dir / "nested" / "cfg.json"
        config = Config.load(config_path=str(path))
        config.save()
        self.assertTrue(path.exists())
        raw = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(raw["config_version"], 1)
        self.assertNotIn("config_path", raw)

    def test_unknown_action_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "未知操作"):
            service._run("clean", self.app_dir, {})

    def test_study_settings_are_applied_and_invalid_ones_ignored(self):
        config = service.load_config(self.app_dir)
        service._apply_study_settings(config, {
            "document": {"min": 30, "max": 45}, "question": {"min": 60, "max": 90},
            "content": {"min": 10, "max": 20}, "sleep": 2.5,
        })
        self.assertEqual((config.study_time.document.min, config.study_time.document.max), (30, 45))
        self.assertEqual((config.study_time.question.min, config.study_time.question.max), (60, 90))
        self.assertEqual(config.sleep_time, 2.5)
        service._apply_study_settings(config, {"question": {"min": 90, "max": 60}, "sleep": -1})
        self.assertEqual(config.study_time.question.min, 60)
        self.assertEqual(config.sleep_time, 2.5)
        service._apply_study_settings(config, {"question": {"min": 1, "max": 99999}})
        self.assertEqual(config.study_time.question.max, 90)
        service._apply_study_settings(config, None)

    def test_tree_filter_keeps_only_selected_sections_and_pages(self):
        def build():
            pages = {
                101: CoursewarePage(page_id=101, page_relation_id=1, page_name="p1", page_content_type=6),
                102: CoursewarePage(page_id=102, page_relation_id=2, page_name="p2", page_content_type=7),
                103: CoursewarePage(page_id=103, page_relation_id=3, page_name="p3", page_content_type=5),
            }
            first = CoursewareSection(section_id=11, section_name="s1",
                                      pages={101: pages[101], 102: pages[102]})
            second = CoursewareSection(section_id=12, section_name="s2", pages={103: pages[103]})
            chapter = CoursewareChapter(chapter_id=21, chapter_name="ch", sections={11: first, 12: second})
            textbook = ModelTextbook(textbook_id=31, textbook_name="tb", status=1, limit=0,
                                     chapters={21: chapter})
            course = ModelCourse(course_id=41, course_name="c", class_id=1, class_user_id=1,
                                 textbooks={31: textbook})
            return {41: course}

        # 裁剪是就地修改, 每次断言都重新构造, 避免上一次的结果影响下一次
        plan = service._filter_tree(build(), {12}, set())
        sections = plan[41].textbooks[31].chapters[21].sections
        self.assertEqual(list(sections), [12])
        only_page = service._filter_tree(build(), set(), {101})
        kept = only_page[41].textbooks[31].chapters[21].sections
        self.assertEqual(list(kept), [11])
        self.assertEqual(list(kept[11].pages), [101])

    def test_options_are_split_from_plain_and_html_stems(self):
        plain = "下列函数中为奇函数的是 A. y=x B. y=x^2 C. y=cos x D. y=2"
        self.assertEqual(service._split_options(plain), "A. y=x\nB. y=x^2\nC. y=cos x\nD. y=2")
        html = "<p>奇函数</p><p>A. y=x</p><p>B. y=x^2</p>"
        self.assertEqual(service._split_options(html), "A. y=x\nB. y=x^2")
        self.assertEqual(service._split_options("判断题 函数必有图像"), "")

    def test_answer_text_is_mapped_to_exact_option_letters(self):
        options = service._split_options("题 A. y=x B. y=x^2 C. y=cos x D. y=2")
        mapping = service._option_map(options)
        self.assertEqual(service._letters_from_answer("y=x^2", mapping), ["B"])
        self.assertEqual(service._letters_from_answer("y=x", mapping), ["A"])
        self.assertEqual(service._letters_from_answer("A,C", mapping), ["A", "C"])
        self.assertEqual(service._letters_from_answer("y=x；y=2", mapping), ["A", "D"])
        self.assertEqual(service._letters_from_answer("无法确定", mapping), [])

    def test_ai_fills_answers_when_platform_returns_none(self):
        page = CoursewarePage(page_id=9, page_relation_id=90, page_name="测验", page_content_type=7)
        page.elements.append(ElementQuestion(questions=[
            ElementQuestion.Question(
                question_id=501, question_score=2, question_content="题 A. y=x B. y=x^2",
                question_type=1,
            ),
        ]))
        section = CoursewareSection(section_id=1, section_name="s", pages={9: page})
        chapter = CoursewareChapter(chapter_id=1, chapter_name="c", sections={1: section})
        textbook = ModelTextbook(textbook_id=11, textbook_name="t", status=1, limit=0, chapters={1: chapter})
        course = ModelCourse(course_id=1, course_name="c", class_id=1, class_user_id=1,
                             textbooks={11: textbook})
        api = AsyncMock()
        api.get_question_answer_list = AsyncMock(return_value=None)
        tiku = unittest.mock.Mock()
        tiku.query.return_value = "y=x^2"
        stats = service.asyncio.run(service._fill_answers(api, {1: course}, tiku))
        self.assertEqual(stats, {"platform": 0, "ai": 1, "missing": 0})
        self.assertEqual(page.elements[0].questions[0].question_answer_list, ["B"])

    def test_platform_answer_wins_and_no_ai_call(self):
        page = CoursewarePage(page_id=9, page_relation_id=90, page_name="测验", page_content_type=7)
        page.elements.append(ElementQuestion(questions=[
            ElementQuestion.Question(question_id=501, question_score=2,
                                     question_content="题 A. 甲 B. 乙", question_type=1),
        ]))
        section = CoursewareSection(section_id=1, section_name="s", pages={9: page})
        chapter = CoursewareChapter(chapter_id=1, chapter_name="c", sections={1: section})
        textbook = ModelTextbook(textbook_id=11, textbook_name="t", status=1, limit=0, chapters={1: chapter})
        course = ModelCourse(course_id=1, course_name="c", class_id=1, class_user_id=1,
                             textbooks={11: textbook})
        answer = unittest.mock.Mock(correctAnswerList=["A"])
        api = AsyncMock()
        api.get_question_answer_list = AsyncMock(return_value={501: answer})
        tiku = unittest.mock.Mock()
        stats = service.asyncio.run(service._fill_answers(api, {1: course}, tiku))
        self.assertEqual(stats, {"platform": 1, "ai": 0, "missing": 0})
        tiku.query.assert_not_called()
        self.assertEqual(page.elements[0].questions[0].question_answer_list, ["A"])

    def test_run_refuses_empty_textbook_tree(self):
        service._run("save", self.app_dir, {"site": "ulearning", "username": "s1", "password": "p"})
        config = service.load_config(self.app_dir)
        course = service.ModelCourse(
            course_id=1, course_name="c", class_id=1, class_user_id=1,
            textbooks={11: service.ModelTextbook(textbook_id=11, textbook_name="t", status=1, limit=0)},
        )
        with patch.object(service, "_prepare_plan", new=AsyncMock(return_value=(AsyncMock(), AsyncMock(), {1: course}))), \
                patch.object(service, "_build_tree", new=AsyncMock(side_effect=lambda api, plan: plan)):
            with self.assertRaisesRegex(RuntimeError, "课件目录为空"):
                service.asyncio.run(service.run_courseware(config, {1}, {11}, True))


class UlearningServiceEntryTests(unittest.TestCase):
    def test_main_strips_config_flag_and_reports_json(self):
        with tempfile.TemporaryDirectory(prefix="ulearning-cli-") as tmp:
            out = Path(tmp) / "out.json"
            code = service.main([
                "save", "-c", str(Path(tmp) / "ignored.ini"), "--app-dir", tmp,
                "--payload", json.dumps({"site": "ulearning", "username": "s1", "password": "p"}),
                "--output", str(out),
            ])
            self.assertEqual(code, 0)
            self.assertTrue(json.loads(out.read_text(encoding="utf-8"))["ok"])

    def test_main_reports_failure_without_traceback(self):
        with tempfile.TemporaryDirectory(prefix="ulearning-cli-") as tmp:
            out = Path(tmp) / "out.json"
            code = service.main([
                "save", "--app-dir", tmp, "--payload", "{}", "--output", str(out),
            ])
            body = json.loads(out.read_text(encoding="utf-8"))
            self.assertEqual(code, 1)
            self.assertFalse(body["ok"])
            self.assertIn("账号和密码", body["error"])


@unittest.skipUnless((ROOT / "solo_config_template.ini").is_file(),
                     "桌面端模板不在发布包内（Web 发布包按设计不含 Windows 单机版）")
class UlearningDesktopTabTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="ulearning-gui-")
        config_path = Path(self.temp.name) / "config.ini"
        shutil.copyfile(ROOT / "solo_config_template.ini", config_path)
        try:
            self.root = tk.Tk()
        except tk.TclError:
            self.temp.cleanup()
            self.skipTest("Desktop widget tests require an available graphical display.")
        self.root.withdraw()
        from solo_gui import SoloWindow
        self.app = SoloWindow(self.root, self.temp.name, config_path)

    def tearDown(self):
        self.app.close()
        self.temp.cleanup()

    def test_tab_exposes_site_account_and_options(self):
        self.assertEqual(self.app.ulearning_site.get(), "ulearning")
        self.assertTrue(self.app.ulearning_anti.get())
        self.assertFalse(self.app.ulearning_full.get())
        self.assertEqual(self.app.ulearning_site_label.cget("text"), "优学院主站")
        self.assertEqual(str(self.app.ulearning_password.get()), "")

    def test_reading_courses_requires_credentials(self):
        with patch("solo_gui.messagebox.showerror") as error:
            self.app.ulearning_fetch_courses()
        error.assert_called_once()
        self.assertFalse(self.app.ulearning_pending)

    def test_selecting_course_selects_its_textbooks(self):
        self.app._ulearning_show_courses([{
            "courseId": 7, "name": "课程", "teacherName": "老师", "learnProgress": 12,
            "textbooks": [{"textbookId": 71, "name": "上册"}, {"textbookId": 72, "name": "下册"}],
        }])
        self.app._ulearning_select("all")
        self.assertEqual(self.app._ulearning_selection(), ({7}, {71, 72}, set(), set()))
        self.app._ulearning_select("none")
        self.assertEqual(self.app._ulearning_selection(), (set(), set(), set(), set()))
        self.assertIn("[ ] 课程 · 老师", self.app.ulearning_course_tree.item("c7", "text"))

    def test_toggle_on_course_row_marks_children(self):
        self.app._ulearning_show_courses([{
            "courseId": 8, "name": "课程二", "teacherName": "", "learnProgress": 0,
            "textbooks": [{"textbookId": 81, "name": "教材"}],
        }])
        self.app._ulearning_checked.add("c8")
        self.app._ulearning_checked.update(self.app.ulearning_course_tree.get_children("c8"))
        self.assertEqual(self.app._ulearning_selection(), ({8}, {81}, set(), set()))

    def test_tree_renders_five_levels_and_filters_by_section(self):
        self.app._ulearning_show_tree([{
            "id": 1, "name": "课程A", "pending": 3, "textbooks": [{
                "id": 11, "name": "教材1", "pending": 3, "chapters": [{
                    "id": 111, "name": "章1", "pending": 3, "sections": [{
                        "id": 1111, "name": "节1", "pending": 2, "pages": [
                            {"id": 11111, "name": "讲解", "type": 6, "complete": False},
                            {"id": 11112, "name": "小测", "type": 7, "complete": True},
                        ],
                    }],
                }],
            }],
        }])
        tree = self.app.ulearning_course_tree
        self.assertEqual(tree.get_children(""), ("c1",))
        self.assertEqual(tree.get_children("c1"), ("t11",))
        self.assertEqual(tree.get_children("t11"), ("h111",))
        self.assertEqual(tree.get_children("h111"), ("s1111",))
        self.assertEqual(tree.get_children("s1111"), ("p11111", "p11112"))
        self.assertEqual(tree.item("p11111", "values"), ("视频", "-"))
        self.assertIn("已完成", tree.item("p11112", "text"))
        self.app._ulearning_checked = {"s1111"}
        self.assertEqual(self.app._ulearning_selection(), (set(), set(), {1111}, set()))

    def test_remove_selected_drops_subtree(self):
        self.app._ulearning_show_courses([{
            "courseId": 9, "name": "课程", "teacherName": "", "learnProgress": 0,
            "textbooks": [{"textbookId": 91, "name": "教材"}],
        }])
        tree = self.app.ulearning_course_tree
        tree.selection_set("t91")
        self.app.ulearning_remove_selected()
        self.assertEqual(tree.get_children("c9"), ())
        self.assertNotIn("t91", self.app._ulearning_names)

    def test_study_payload_rejects_bad_values(self):
        self.assertEqual(self.app._ulearning_study_payload()["sleep"], 1.0)
        self.app.ulearning_study["question"][0].set("90")
        self.app.ulearning_study["question"][1].set("60")
        with self.assertRaisesRegex(ValueError, "最小值"):
            self.app._ulearning_study_payload()
        self.app.ulearning_study["question"][0].set("abc")
        with self.assertRaisesRegex(ValueError, "整数"):
            self.app._ulearning_study_payload()
        self.app.ulearning_study["question"][0].set("60")
        self.app.ulearning_study["question"][1].set("60")
        self.app.ulearning_sleep.set("999")
        with self.assertRaisesRegex(ValueError, "0 到 120"):
            self.app._ulearning_study_payload()

    def test_log_pump_forwards_child_output(self):
        log_path = Path(self.temp.name) / "child.log"
        log_path.write_text("第一行\n第二行\n", encoding="utf-8")
        process = unittest.mock.Mock()
        process.poll.return_value = 0
        code = self.app._pump_ulearning_log(process, log_path)
        self.assertEqual(code, 0)
        self.assertFalse(log_path.exists())
        lines = []
        while True:
            try:
                kind, line = self.app.ulearning_results.get_nowait()
            except Exception:
                break
            self.assertEqual(kind, "log")
            lines.append(line.strip())
        self.assertEqual(lines, ["第一行", "第二行"])


if __name__ == "__main__":
    unittest.main()
