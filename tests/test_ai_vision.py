import base64
import json
import unittest
from unittest.mock import Mock, patch

import httpx

from api.answer import AI
from api.base import Account, Chaoxing, StudyResult
from api.decode import decode_questions_info
from api.vision import AI_PATHS, AIAnswerError, DEEPSEEK_ENDPOINT, _read_image, parse_ai_answer
from tests.test_grouped_questions import reading_form, reading_item


CDN = "https://p.ananas.chaoxing.com/"
HTML = f"""<form><div class="singleQuesId" data="10">
  <div class="TiMu" data="0"><div class="Zy_TItle">
    Before<img src="{CDN}thumbnail" data-original="{CDN}stem">after
  </div></div><ul>
    <li aria-label="B">B before<img src="{CDN}option-b">after B</li>
    <li aria-label="A"><img src="{CDN}option-a"></li>
  </ul>
</div></form>"""


def make_ai():
    ai = AI()
    ai.endpoint = "https://gateway.invalid/v1"
    ai.model = "fixture-model"
    ai.key = "fixture-key"
    ai.http_proxy = ""
    ai.min_interval_seconds = 0
    ai.vision_enabled = True
    return ai


def answer_json(*items):
    return json.dumps({"status": "ok", "answers": items, "error": None}, ensure_ascii=False)


def fake_answer(protocol, answer=None):
    answer = answer_json("A") if answer is None else answer
    if protocol == "responses":
        return {"output": [{"type": "message", "content": [{"type": "output_text", "text": answer}]}]}
    if protocol == "chat_completions":
        return {"choices": [{"message": {"content": answer}}]}
    return {"content": [{"type": "text", "text": answer}]}


class AIVisionTests(unittest.TestCase):
    def setUp(self):
        self.question, = decode_questions_info(HTML)["questions"]
        self.ai = make_ai()

    def test_parser_preserves_original_source_and_dom_order(self):
        parts = self.question["content_parts"]
        self.assertEqual(self.question["image_choice_labels"], ["B", "A"])
        self.assertEqual([kind for kind, _ in parts], ["text", "image", "text", "image", "text", "image"])
        self.assertEqual([value for kind, value in parts if kind == "image"],
                         [CDN + "stem", CDN + "option-b", CDN + "option-a"])
        for index, terms in ((0, ("Before",)), (2, ("after", "B before")), (4, ("after B", "A."))):
            for term in terms:
                self.assertIn(term, parts[index][1])

    def test_reading_passage_and_child_order(self):
        html = reading_form(reading_item("0", "a",
                            f'<li>A Alpha<img src="{CDN}choice">ending</li><li>B Beta</li>',
                            stem=f'Before<img src="{CDN}child">after'))
        html = html.replace("First paragraph.", f'First<img src="{CDN}passage">paragraph.')
        child = decode_questions_info(html)["questions"][1]["children"][0]
        self.assertEqual([value for kind, value in child["content_parts"] if kind == "image"],
                         [CDN + "passage", CDN + "child", CDN + "choice"])
        self.assertEqual(child["image_choice_labels"], ["A", "B"])

    def test_legacy_stem_only_vision_provider_can_still_return_option_text(self):
        html = HTML.replace(f'<li aria-label="B">B before<img src="{CDN}option-b">after B</li>',
                            '<li>B Nebula</li>')
        html = html.replace(f'<li aria-label="A"><img src="{CDN}option-a"></li>', '<li>A Galaxy</li>')
        question, = decode_questions_info(html)["questions"]
        matcher = Chaoxing(Account("fixture", "fixture"), Mock(DISABLE=False))
        self.assertEqual(matcher._match_reading_answer(question, "Galaxy"), "A")
        self.assertEqual(matcher._match_reading_answer(self.question, "before"), "")

    def _run_gateway(self, result):
        calls = []

        def handler(request):
            protocol = next(key for key, path in AI_PATHS.items() if request.url.path == "/v1" + path)
            payload = json.loads(request.content)
            calls.append((protocol, request, payload))
            return result(protocol)

        client = httpx.Client(transport=httpx.MockTransport(handler))
        with patch("api.answer.httpx.Client", return_value=client), \
                patch("api.vision._read_image", side_effect=lambda url: ("image/png", url.encode())) as loader, \
                patch("api.answer.CacheDAO") as cache:
            cache.return_value.get_cache.return_value = "B"
            answer, = self.ai.query_all([self.question])
            cache.return_value.get_cache.assert_not_called()
            cache.return_value.add_cache.assert_not_called()
        return answer, calls, loader.call_count

    def test_protocol_order_and_interleaving_in_all_payloads(self):
        def result(protocol):
            if protocol != "anthropic":
                return httpx.Response(404)
            return httpx.Response(200, json=fake_answer(protocol))

        answer, calls, loads = self._run_gateway(result)
        self.assertEqual(answer, "A")
        self.assertEqual(loads, 3)
        self.assertEqual([protocol for protocol, _, _ in calls], list(AI_PATHS))
        pairs = (("input", "input_image"), ("messages", "image_url"), ("messages", "image"))
        for (protocol, request, payload), (field, image_type) in zip(calls, pairs):
            content = payload[field][-1]["content"]
            self.assertEqual([index for index, block in enumerate(content) if block["type"] == image_type],
                             [1, 3, 5])
            self.assertIn("after B", content[4]["text"])
            for i, image in enumerate(("stem", "option-b", "option-a")):
                block = content[2*i + 1]
                if protocol == "anthropic":
                    self.assertNotIn("authorization", request.headers)
                    self.assertEqual(request.headers["x-api-key"], "fixture-key")
                    data = block["source"]["data"]
                else:
                    self.assertNotIn("x-api-key", request.headers)
                    self.assertEqual(request.headers["authorization"], "Bearer fixture-key")
                    url = block["image_url"]
                    data = (url if isinstance(url, str) else url["url"]).split(",", 1)[1]
                self.assertEqual(base64.b64decode(data).decode(), CDN + image)

    def test_responses_success_short_circuits(self):
        answer, calls, _ = self._run_gateway(lambda protocol: httpx.Response(200, json=fake_answer(protocol)))
        self.assertEqual(answer, "A")
        self.assertEqual([protocol for protocol, _, _ in calls], ["responses"])

    def test_invalid_letters_or_all_protocols_failed(self):
        answer, calls, _ = self._run_gateway(
            lambda protocol: httpx.Response(200, json=fake_answer(protocol, answer_json("Z"))))
        self.assertIsNone(answer)
        self.assertEqual(len(calls), 3)
        self.assertFalse(self.ai._protocols)

    def test_cached_text_protocol_does_not_change_image_probe_order(self):
        self.ai._protocols[False] = "anthropic"
        answer, calls, _ = self._run_gateway(lambda protocol: httpx.Response(200, json=fake_answer(protocol)))
        self.assertEqual(answer, "A")
        self.assertEqual(calls[0][0], "responses")

    def test_text_request_and_connection_check_use_protocol_detection(self):
        calls = []

        def handler(request):
            calls.append(request.url.path)
            if request.url.path != "/v1/messages":
                return httpx.Response(404)
            payload = json.loads(request.content)
            self.assertEqual(payload["messages"][0]["content"][0]["type"], "text")
            message = payload.get("system", "")
            return httpx.Response(200, json=fake_answer("anthropic", "2" if "single digit" in message else
                                                      answer_json("sample")))

        transport = httpx.MockTransport(handler)
        httpx_client = httpx.Client
        with patch("api.answer.httpx.Client",
                   side_effect=lambda **kwargs: httpx_client(transport=transport)):
            self.assertTrue(self.ai.check_llm_connection())
            self.assertEqual(self.ai._query({"type": "completion", "title": "Fill", "options": ""}), "sample")
        self.assertEqual(calls, ["/v1/responses", "/v1/chat/completions", "/v1/messages", "/v1/messages"])

    def test_recover_from_explicit_error_and_disguised_refusal(self):
        self.question.update(type="completion", blank_count=2)
        replies = {
            "responses": '{"status":"error","answers":[],"error":"IMAGE_UNREADABLE"}',
            "chat_completions": answer_json("1", "抱歉，识别失败。"),
            "anthropic": answer_json("1", "2"),
        }
        answer, calls, _ = self._run_gateway(
            lambda protocol: httpx.Response(200, json=fake_answer(protocol, replies[protocol])))
        self.assertEqual(answer, "1\n2")
        self.assertEqual([protocol for protocol, _, _ in calls], list(AI_PATHS))
        self.assertEqual(self.ai._protocols, {True: "anthropic"})

    def test_unusable_output_has_a_known_failure_code(self):
        question = {"type": "completion", "blank_count": 2}
        for text, code in (
            ("看不清题目", "MODEL_FAILURE_TEXT"),
            (answer_json("无法辨认图片", "2"), "MODEL_FAILURE_TEXT"),
            (answer_json("1\n识别失败", "2"), "MODEL_FAILURE_TEXT"),
            (answer_json("1"), "INVALID_ANSWER_COUNT"),
            ('{"Answer":["1","2"]}', "INVALID_SCHEMA"),
            ('{"status":"error","answers":[],"error":"unknown"}', "INVALID_SCHEMA"),
            ('{"status":"ok","status":"error","answers":[],"error":null}', "INVALID_JSON"),
            ('{"status":"error","answers":[],"error":"NO_CONFIDENT_ANSWER"}', "NO_CONFIDENT_ANSWER"),
        ):
            with self.subTest(code=code, text=text), self.assertRaisesRegex(AIAnswerError, f"^{code}$"):
                parse_ai_answer(text, question, True)

    def test_official_deepseek_paths_and_structured_mode(self):
        self.ai.endpoint = DEEPSEEK_ENDPOINT + "/v1"
        calls = []

        def handler(request):
            payload = json.loads(request.content)
            calls.append(request.url.path)
            if len(calls) == 1:
                self.assertEqual(payload["text"]["format"]["type"], "json_schema")
                return httpx.Response(200, json={"status": "incomplete"})
            if len(calls) == 2:
                self.assertEqual(payload["response_format"], {"type": "json_object"})
                return httpx.Response(200, json={"choices": [{"finish_reason": "length", "message": {"content": answer_json("A")}}]})
            self.assertEqual(request.headers["x-api-key"], "fixture-key")
            return httpx.Response(200, json=fake_answer("anthropic"))

        gateway = httpx.Client(transport=httpx.MockTransport(handler))
        with patch("api.answer.httpx.Client", return_value=gateway), \
                patch("api.vision._read_image", return_value=("image/png", b"fixture")):
            result = self.ai._query(self.question)
        self.assertEqual(result, "A")
        self.assertEqual(calls, ["/v1/responses", "/chat/completions", "/anthropic/v1/messages"])

    def test_legacy_cached_failure_is_not_used_or_written_back(self):
        question = {"type": "completion", "title": "Fixture", "options": ""}
        with patch("api.answer.CacheDAO") as cache, patch.object(self.ai, "_query_all", return_value=[None]) as query:
            cache.return_value.get_cache.return_value = "识别失败"
            self.assertEqual(self.ai.query_all([question]), [None])
            query.assert_called_once()
            cache.return_value.add_cache.assert_not_called()

    def test_image_download_failure_and_opt_out_do_not_contact_model(self):
        for enabled in (True, False):
            with self.subTest(enabled=enabled):
                self.ai.vision_enabled = enabled
                with patch("api.vision._read_image", side_effect=ValueError), \
                        patch("api.answer.httpx.Client") as transport:
                    self.assertIsNone(self.ai._query(self.question))
                transport.assert_not_called()

    def test_an_image_failure_does_not_write_an_empty_quiz(self):
        self._assert_no_write(HTML, Mock(DISABLE=False, query_all=Mock(return_value=[None])))

    def test_all_ai_protocols_failing_do_not_guess_on_text_quiz(self):
        html = """<form><div class="singleQuesId" data="10"><div class="TiMu" data="2">
                  <div class="Zy_TItle">Fill a blank</div></div></div></form>"""
        with patch.object(self.ai, "query_all", return_value=[None]):
            self._assert_no_write(html, self.ai)

    def _assert_no_write(self, html, bank):
        session = Mock()
        session.get.return_value = Mock(status_code=200, text=html)
        with patch("api.base.SessionManager.get_session", return_value=session), \
                patch("api.base.random_answer") as random_answer:
            result = Chaoxing(Account("fixture", "fixture"), bank).study_work(
                {"courseId": "1", "clazzId": "2"},
                {"jobid": "work-3", "enc": "fixture"},
                {"knowledgeid": "4", "ktoken": "fixture", "cpi": "5"},
            )
        self.assertEqual(result, StudyResult.ERROR)
        random_answer.assert_not_called()
        session.post.assert_not_called()

    def test_image_reader_rejects_untrusted_origin_before_request(self):
        for url in ("http://p.ananas.chaoxing.com/a.png", "https://127.0.0.1/a.png",
                    "https://p.ananas.chaoxing.com:444/a.png", "https://p.ananas.chaoxing.com.fake/a.png"):
            with self.subTest(url=url), patch("api.vision.httpx.stream") as stream:
                with self.assertRaises(ValueError):
                    _read_image(url)
                stream.assert_not_called()
