# -*- coding: utf-8 -*-
"""string-similarity (v4) 的 Python 等价实现。

OCS 使用 npm 包 `string-similarity` 的 `compareTwoStrings` / `findBestMatch`。
该算法是 bigram 的 Dice 系数（Sorensen-Dice），必须逐位对齐，
否则阈值 0.6 附近的判定会与原实现不一致。
"""

from typing import Any, Dict, List, Optional

__all__ = ["compare_two_strings", "find_best_match"]


def compare_two_strings(first: str, second: str) -> float:
    """对齐 string-similarity@4 的 compareTwoStrings。

    1. 去掉所有空白
    2. 完全相同 -> 1.0；任一长度 < 2 -> 0.0
    3. 以 first 的 bigram 计数表做多重集交集
    4. 返回 2 * intersection / (len(first) + len(second) - 2)
    """
    first = "".join(str(first).split())
    second = "".join(str(second).split())

    if first == second:
        return 1.0
    if len(first) < 2 or len(second) < 2:
        return 0.0

    first_bigrams: Dict[str, int] = {}
    for i in range(len(first) - 1):
        bigram = first[i : i + 2]
        first_bigrams[bigram] = first_bigrams.get(bigram, 0) + 1

    intersection_size = 0
    for i in range(len(second) - 1):
        bigram = second[i : i + 2]
        count = first_bigrams.get(bigram, 0)
        if count > 0:
            first_bigrams[bigram] = count - 1
            intersection_size += 1

    return (2.0 * intersection_size) / (len(first) + len(second) - 2)


def find_best_match(target: str, candidates: List[str]) -> Dict[str, Any]:
    """对齐 findBestMatch(target, ratings)：返回最高分项，同分保留先出现者。"""
    best: Optional[Dict[str, Any]] = None
    for candidate in candidates:
        rating = compare_two_strings(target, candidate)
        if best is None or rating > best["rating"]:
            best = {"rating": rating, "target": candidate}

    if best is None:
        return {"ratings": [], "bestMatch": {"rating": 0.0, "target": ""},
                "bestMatchIndex": -1}

    ratings = [
        {"rating": compare_two_strings(target, c), "target": c} for c in candidates
    ]
    return {
        "ratings": ratings,
        "bestMatch": best,
        "bestMatchIndex": candidates.index(best["target"]),
    }
