# -*- coding: utf-8 -*-
"""OCS 匹配内核接入层（api/ocs_matcher.py）回归测试。

重点覆盖原 ``api/base.py`` 的两处已知缺陷：
1. ``is_subsequence("TCP", "TCP/IP协议")`` 误命中；
2. 标点/全角差异导致相似度掉到阈值以下。
"""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from api.ocs_matcher import (  # noqa: E402
    apply_answers,
    match_answer,
    options_to_list,
    resolve_question,
)


class OptionsToListTests(unittest.TestCase):
    def test_newline_text_is_split(self):
        self.assertEqual(options_to_list("A、甲\nB、乙"), ["A、甲", "B、乙"])

    def test_list_passthrough_and_none(self):
        self.assertEqual(options_to_list(["A、甲", " "]), ["A、甲"])
        self.assertEqual(options_to_list(None), [])
        self.assertEqual(options_to_list(""), [])

    def test_crlf_normalised(self):
        self.assertEqual(options_to_list("A、甲\r\nB、乙"), ["A、甲", "B、乙"])


class SingleChoiceTests(unittest.TestCase):
    def test_plain_letter_answer(self):
        self.assertEqual(match_answer("single", "A、甲\nB、乙", "B"), "B")

    def test_no_false_positive_on_prefix_option(self):
        """答案 TCP 不能落到 TCP/IP协议（子序列判定的经典误判）。"""
        options = "A、TCP/IP协议\nB、TCP"
        self.assertEqual(match_answer("single", options, "TCP"), "B")

    def test_punctuation_difference_still_matches(self):
        options = "A、北京，上海\nB、广州"
        self.assertEqual(match_answer("single", options, "北京上海"), "A")

    def test_fullwidth_answer_matches(self):
        options = "A、ABC\nB、DEF"
        self.assertEqual(match_answer("single", options, "ａｂｃ"), "A")

    def test_judgement_like_options_under_single(self):
        self.assertEqual(match_answer("single", "A、对\nB、错", "错误"), "B")


class MultipleChoiceTests(unittest.TestCase):
    def test_letters_answer(self):
        self.assertEqual(match_answer("multiple", "A、甲\nB、乙\nC、丙", "AB"), "AB")

    def test_list_answers_are_merged(self):
        """题库以列表返回多段答案时不能只取第一项。"""
        options = "A、甲\nB、乙\nC、丙"
        self.assertEqual(match_answer("multiple", options, ["甲", "丙"]), "AC")
        self.assertEqual(match_answer("multiple", options, ["A", "C"]), "AC")
        self.assertEqual(match_answer("multiple", options, ["甲", "丙"]),
                         match_answer("multiple", options, "甲#丙"))

    def test_text_answers_with_separator(self):
        options = "A、计算机网络\nB、数据结构\nC、操作系统"
        self.assertEqual(match_answer("multiple", options, "计算机网络#操作系统"), "AC")

    def test_more_specific_option_not_confused(self):
        options = "A、网络\nB、计算机网络\nC、数据库"
        self.assertEqual(match_answer("multiple", options, "计算机网络"), "B")


class JudgementAndCompletionTests(unittest.TestCase):
    def test_judgement_true_false(self):
        self.assertEqual(match_answer("judgement", "A、对\nB、错", "对"), "true")
        self.assertEqual(match_answer("judgement", "A、对\nB、错", "错误"), "false")

    def test_shortanswer_passthrough(self):
        """简答题没有选项，题库命中就应保留原文，否则覆盖率永远为 0。"""
        self.assertEqual(
            match_answer("shortanswer", "", "全心全意为人民服务"),
            "全心全意为人民服务",
        )

    def test_completion_joins_with_hash(self):
        self.assertEqual(match_answer("completion", "", "北京#上海"), "北京#上海")

    def test_empty_answer_returns_blank(self):
        self.assertEqual(match_answer("single", "A、甲\nB、乙", ""), "")
        self.assertEqual(match_answer("single", "A、甲\nB、乙", None), "")
        self.assertEqual(match_answer("single", "A、甲\nB、乙", []), "")


class ApplyAnswersTests(unittest.TestCase):
    def test_hit_count_and_order(self):
        questions = [
            {"id": "1", "type": "single", "options": "A、甲\nB、乙"},
            {"id": "2", "type": "single", "options": "A、甲\nB、乙"},
        ]
        hit, answers = apply_answers(questions, ["B", None])
        self.assertEqual(hit, 1)
        self.assertEqual(answers, ["B", ""])

    def test_resolve_question_ignores_bad_question(self):
        self.assertEqual(resolve_question({}, "A"), "")
        self.assertEqual(resolve_question({"type": "single"}, "A"), "")


if __name__ == "__main__":
    unittest.main(verbosity=2)
