# -*- coding: utf-8 -*-
"""OCS 题型求解器（单选 / 多选 / 判断 / 填空）的 Python 移植。

逐函数对应 `ocs/packages/core/src/core/worker/resolvers/*.ts`。
"""

from typing import Dict, List, Optional, Sequence

from . import strings as S
from .similarity import compare_two_strings

__all__ = [
    "resolve_single",
    "resolve_multiple",
    "resolve_judgement",
    "resolve_completion",
    "is_judgement_options",
    "disambiguate_similar_options",
]

CORRECT_WORDS = [
    "是", "对", "正确", "确定", "√", "对的", "是的", "正确的",
    "true", "True", "T", "yes", "1",
]
INCORRECT_WORDS = [
    "非", "否", "错", "错误", "×", "X", "错的", "不对", "不正确的",
    "不正确", "不是", "不是的", "false", "False", "F", "no", "0",
]


def _judgement_matches(target: str, words: Sequence[str]) -> bool:
    probe = S.clear_string(S.remove_redundant(target), "√", "×")
    for word in words:
        if S.clear_string(S.remove_redundant(word), "√", "×") == probe:
            return True
    return False


def is_judgement_options(options: Sequence[str]) -> bool:
    if len(options) != 2:
        return False
    has_correct = any(_judgement_matches(o, CORRECT_WORDS) for o in options)
    has_incorrect = any(_judgement_matches(o, INCORRECT_WORDS) for o in options)
    return has_correct and has_incorrect


def _arbitrate_tie(answers: List[str], opt_a: str, opt_b: str) -> int:
    """同分并列仲裁：符号维度 -> 标点维度；无法区分返回 -1。"""
    evidences = (
        lambda s: S.normalize_string_keep_sign(S.remove_redundant(s)),
        lambda s: S.symbol_fallback(S.remove_redundant(s)),
    )
    for evidence in evidences:
        hit_a = any(evidence(a) == evidence(opt_a) for a in answers)
        hit_b = any(evidence(a) == evidence(opt_b) for a in answers)
        if hit_a != hit_b:
            return 1 if hit_a else 0
    return -1


def disambiguate_similar_options(
    options: List[str],
    ratings: List[float],
    answers: Optional[List[str]] = None,
    threshold: float = 0.6,
) -> List[str]:
    """两两比较选项文本相似度，过于相似时保留评分更高者。"""
    if len(options) <= 1:
        return list(options)

    normalized = [S.normalize_string(S.remove_redundant(o)) for o in options]
    eliminated = set()

    for i in range(len(options)):
        if i in eliminated:
            continue
        for j in range(i + 1, len(options)):
            if j in eliminated:
                continue
            pairwise = compare_two_strings(normalized[i], normalized[j])
            if pairwise <= threshold:
                continue
            if ratings[i] == ratings[j]:
                loser = _arbitrate_tie(answers, options[i], options[j]) if answers else -1
                if loser == -1:
                    continue
                if loser == 1:
                    eliminated.add(j)
                    continue
                eliminated.add(i)
                break
            if ratings[i] > ratings[j]:
                eliminated.add(j)
            else:
                eliminated.add(i)
                break

    return [opt for idx, opt in enumerate(options) if idx not in eliminated]


def resolve_single(
    answers: List[str], options: List[str], separators: Optional[List[str]] = None
) -> Dict:
    """单选：归一化精确 -> 相似度 > 0.6 -> 纯字母兜底 -> 多片段合并重试。"""
    all_answer: List[str] = []
    for answer in answers:
        all_answer.extend(S.split_answer(answer, separators))

    option_strings = [S.remove_redundant(o) for o in options]

    # 阶段 1：归一化精确匹配 + 并列消歧
    normalized = S.answer_normalized_match(all_answer, option_strings)
    if normalized:
        candidates = list(normalized)
        if len(candidates) > 1:
            by_sign = S.disambiguate_by_sign(all_answer, candidates)
            if by_sign:
                candidates = by_sign
        if len(candidates) > 1:
            by_punct = S.disambiguate_by_punctuation(all_answer, candidates)
            if by_punct:
                candidates = by_punct
        try:
            index = option_strings.index(candidates[0])
        except ValueError:
            index = -1
        if index != -1:
            return {"finish": True, "option": options[index]}

    # 阶段 2：相似度最优
    ratings = S.answer_similar(all_answer, option_strings)
    best_index = -1
    best_rating = 0.0
    for idx, item in enumerate(ratings):
        if item["rating"] > best_rating:
            best_rating = item["rating"]
            best_index = idx

    if best_index != -1 and best_rating > 0.6:
        best_option = options[best_index]
        tied = [opt for idx, opt in enumerate(options) if ratings[idx]["rating"] == best_rating]
        if len(tied) > 1:
            strict = S.disambiguate_by_sign(all_answer, tied)
            if not strict:
                strict = S.disambiguate_by_punctuation(all_answer, tied)
            if strict:
                best_option = strict[0]
        return {
            "finish": True,
            "option": best_option,
            "ratings": [r["rating"] for r in ratings],
        }

    # 阶段 3：纯 ABCD 兜底（单选只接受单字母）
    for answer in all_answer:
        ans = S.resolve_plain_answer("".join(str(answer).split()))
        if ans and len(ans) == 1:
            index = S.get_order_by_char(ans)
            if index != -1 and index < len(option_strings):
                return {"finish": True, "option": options[index]}

    # 阶段 4：多片段合并后重试
    if len(all_answer) > 1:
        merged = "".join(all_answer)
        retry = resolve_single([merged], options, separators)
        if retry["finish"]:
            return retry

    return {"finish": False, "allAnswer": all_answer, "options": option_strings}


def resolve_multiple(
    result_answers: List[str],
    options: List[str],
    separators: Optional[List[str]] = None,
) -> Dict:
    """多选：归一化（答案⊇选项）-> 相似度 + 领先度消歧 -> 空格兜底 -> 纯字母兜底。"""
    option_strings = [S.remove_redundant(o) for o in options]

    def build_groups(splitter) -> tuple:
        groups = []
        for raw in result_answers:
            answers = splitter((raw or "").strip())

            # 阶段 1：归一化包含式匹配
            norm_group = {"options": [], "answers": [], "ratings": [],
                          "similarSum": 0.0, "similarCount": 0}
            for opt in S.answer_normalized_match(answers, option_strings):
                idx = option_strings.index(opt) if opt in option_strings else -1
                if idx == -1:
                    continue
                matched_ans = None
                for answer in answers:
                    na = S.normalize_string(S.remove_redundant(answer))
                    no = S.normalize_string(S.remove_redundant(opt))
                    if na == no or no in na:
                        matched_ans = answer
                        break
                if matched_ans is None:
                    continue
                norm_group["options"].append(options[idx])
                norm_group["answers"].append(matched_ans)
                na = S.normalize_string(S.remove_redundant(matched_ans))
                no = S.normalize_string(S.remove_redundant(opt))
                rating = 1.0 if na == no else 0.8
                norm_group["ratings"].append(rating)
                norm_group["similarSum"] += rating
                norm_group["similarCount"] += 1

            if len(norm_group["options"]) > 1:
                strict = S.disambiguate_by_sign(answers, norm_group["options"])
                narrowed = strict or S.disambiguate_by_punctuation(
                    answers, norm_group["options"]
                )
                if narrowed:
                    keep = [norm_group["options"].index(o) for o in narrowed]
                    norm_group["options"] = narrowed
                    norm_group["answers"] = [norm_group["answers"][i] for i in keep]
                    norm_group["ratings"] = [norm_group["ratings"][i] for i in keep]

            kept = disambiguate_similar_options(
                norm_group["options"], norm_group["ratings"], answers
            )
            kept_idx = [norm_group["options"].index(o) for o in kept]
            norm_group["options"] = kept
            norm_group["answers"] = [norm_group["answers"][i] for i in kept_idx]
            norm_group["ratings"] = [norm_group["ratings"][i] for i in kept_idx]
            norm_group["similarCount"] = len(norm_group["options"])
            norm_group["similarSum"] = sum(norm_group["ratings"])

            # 阶段 2：相似度匹配
            rating_group = {"options": [], "answers": [], "ratings": [],
                            "similarSum": 0.0, "similarCount": 0}
            for idx, item in enumerate(S.answer_similar_with_gap(answers, option_strings)):
                if item["rating"] > 0.6:
                    rating_group["options"].append(options[idx])
                    rating_group["answers"].append(item["target"])
                    rating_group["ratings"].append(item["rating"])
                    rating_group["similarSum"] += item["rating"]
                    rating_group["similarCount"] += 1

            kept2 = disambiguate_similar_options(
                rating_group["options"], rating_group["ratings"], answers
            )
            kept2_idx = [rating_group["options"].index(o) for o in kept2]
            rating_group["options"] = kept2
            rating_group["answers"] = [rating_group["answers"][i] for i in kept2_idx]
            rating_group["ratings"] = [rating_group["ratings"][i] for i in kept2_idx]
            rating_group["similarCount"] = len(rating_group["options"])
            rating_group["similarSum"] = sum(rating_group["ratings"])

            best = sorted(
                [norm_group, rating_group],
                key=lambda g: -(g["similarCount"] * 100 + g["similarSum"]),
            )[0]
            groups.append(best)

        ordered = sorted(
            [g for g in groups if g["similarCount"] != 0],
            key=lambda g: -(g["similarCount"] * 100 + g["similarSum"]),
        )
        return ordered, groups

    normal_sorted, _ = build_groups(lambda a: S.split_answer(a, separators))
    if normal_sorted:
        return {"finish": True, "options": normal_sorted[0]["options"], "groups": normal_sorted}

    def space_splitter(answer: str) -> List[str]:
        normal = S.split_answer(answer, separators)
        if len(normal) > 1:
            return normal
        safe = S.split_answer_by_space_safely(answer)
        return safe if safe else normal

    fallback_sorted, _ = build_groups(space_splitter)
    if fallback_sorted:
        return {"finish": True, "options": fallback_sorted[0]["options"], "groups": fallback_sorted}

    # 阶段 3：纯字母兜底
    plain_options: List[str] = []
    for answer in result_answers:
        plain = S.resolve_plain_answer("".join(str(answer).split()))
        if not plain:
            continue
        for char in plain:
            idx = S.get_order_by_char(char)
            if idx != -1 and idx < len(options):
                plain_options.append(options[idx])

    if plain_options:
        unique: List[str] = []
        for item in plain_options:
            if item not in unique:
                unique.append(item)
        return {"finish": True, "plainOptions": unique}

    return {"finish": False}


def resolve_judgement(
    answer_groups: List[List[str]], options: List[str]
) -> Dict:
    for answers in answer_groups:
        show_correct = next(
            (a for a in answers if _judgement_matches(a, CORRECT_WORDS)), None
        )
        show_incorrect = next(
            (a for a in answers if _judgement_matches(a, INCORRECT_WORDS)), None
        )
        if show_correct or show_incorrect:
            for option in options:
                text_correct = _judgement_matches(option, CORRECT_WORDS)
                text_incorrect = _judgement_matches(option, INCORRECT_WORDS)
                if show_correct and text_correct:
                    return {"finish": True, "option": option}
                if show_incorrect and text_incorrect:
                    return {"finish": True, "option": option}
            return {"finish": False}
    return {"finish": False}


def resolve_completion(
    answer_groups: List[List[str]],
    blank_count: int,
    separators: Optional[List[str]] = None,
) -> Dict:
    for answers in answer_groups:
        ans = [a for a in answers if a]
        if len(ans) == 1:
            ans = S.split_answer(ans[0], separators)
        if ans and (len(ans) == blank_count or blank_count == 1):
            if len(ans) == blank_count:
                return {"finish": True, "answers": ans}
            return {"finish": True, "answers": [" ".join(ans)]}

    if blank_count > 1:
        for answers in answer_groups:
            ans = [a for a in answers if a]
            if len(ans) != 1:
                continue
            space_split = S.split_answer_by_space_safely(ans[0])
            if space_split and len(space_split) == blank_count:
                return {"finish": True, "answers": space_split}

    return {"finish": False}
