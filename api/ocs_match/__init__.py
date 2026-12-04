# -*- coding: utf-8 -*-
"""OCS 答题匹配内核（Python 移植）。

来源：https://github.com/ocsjs/ocsjs （分支 5.0，packages/core）逐函数移植，
零第三方依赖，只保留纯匹配逻辑（不含题库网络请求与服务端）：

- ``strings.py``     归一化 / 选项标签剥离 / 答案切分
- ``similarity.py``  string-similarity@4 的 Dice bigram 相似度
- ``resolvers.py``   单选 / 多选 / 判断 / 填空 四类求解器
- ``api.py``         ``solve()`` / ``to_submit_answer()`` 入口

相比 ``api/base.py`` 原有的「子序列 + 0.8 相似度」两档匹配，本内核提供：
归一化精确匹配（忽略标点/全角）、方向约束（答案 ⊇ 选项，避免 TCP 命中
TCP/IP协议）、符号/标点两级并列消歧、以及多选的领先度消歧。
"""

from .api import LETTERS, normalize_type, solve, to_submit_answer
from .resolvers import (
    is_judgement_options,
    resolve_completion,
    resolve_judgement,
    resolve_multiple,
    resolve_single,
)
from .strings import (
    answer_normalized_match,
    answer_similar,
    clear_string,
    normalize_string,
    remove_redundant,
    resolve_plain_answer,
    split_answer,
)

__all__ = [
    "solve",
    "to_submit_answer",
    "normalize_type",
    "LETTERS",
    "resolve_single",
    "resolve_multiple",
    "resolve_judgement",
    "resolve_completion",
    "is_judgement_options",
    "clear_string",
    "normalize_string",
    "remove_redundant",
    "split_answer",
    "resolve_plain_answer",
    "answer_normalized_match",
    "answer_similar",
]
