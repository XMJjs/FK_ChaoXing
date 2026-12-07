"""Ordered image inputs shared by the question parser and AI transports."""
import base64
import json
import re
from urllib.parse import urlsplit

import httpx


AI_PROTOCOLS = ("responses", "chat_completions", "anthropic")
AI_PATHS = {"responses": "/responses", "chat_completions": "/chat/completions",
            "anthropic": "/messages"}
IMAGE_HOSTS = {"p.ananas.chaoxing.com"}
MAX_IMAGE_BYTES = 4 * 1024 * 1024
MAX_QUESTION_BYTES = 16 * 1024 * 1024
MAX_IMAGES = 20


def _read_image(url):
    url = "https:" + url if url.startswith("//") else url
    parts = urlsplit(url)
    if (parts.scheme != "https" or parts.hostname not in IMAGE_HOSTS
            or parts.username is not None or parts.password is not None
            or parts.port not in (None, 443)):
        raise ValueError("Unsupported question image host")
    with httpx.stream("GET", url, follow_redirects=False, trust_env=False,
                      timeout=10, headers={"Accept-Encoding": "identity"}) as response:
        response.raise_for_status()
        data = bytearray()
        for chunk in response.iter_bytes(chunk_size=65536):
            data.extend(chunk)
            if len(data) > MAX_IMAGE_BYTES:
                raise ValueError("Question image too large")
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        mime = "image/png"
    elif data.startswith(b"\xff\xd8\xff"):
        mime = "image/jpeg"
    elif data.startswith((b"GIF87a", b"GIF89a")):
        mime = "image/gif"
    elif data.startswith(b"RIFF") and data[8:12] == b"WEBP":
        mime = "image/webp"
    else:
        raise ValueError("Unsupported question image format")
    return mime, bytes(data)


def encode_content(parts):
    images = [value for kind, value in parts if kind == "image"]
    if len(images) > MAX_IMAGES:
        raise ValueError("Too many question images")
    result = []
    total = 0
    payloads = {}
    for kind, value in parts:
        if kind == "text":
            if value:
                result.append({"type": "input_text", "text": value})
            continue
        if value not in payloads:
            mime, data = _read_image(value)
            payloads[value] = (mime, len(data), base64.b64encode(data).decode("ascii"))
        mime, size, encoded = payloads[value]
        total += size
        if total > MAX_QUESTION_BYTES:
            raise ValueError("Question images exceed total size limit")
        result.append({"type": "input_image", "image_url": f"data:{mime};base64,{encoded}"})
    return result


def render_content(content, protocol):
    blocks = []
    for block in content:
        if block["type"] == "input_text":
            blocks.append({"type": "text", "text": block["text"]})
        else:
            url = block["image_url"]
            if protocol == "anthropic":
                mime, encoded = url[5:].split(";base64,", 1)
                blocks.append({"type": "image", "source": {
                    "type": "base64", "media_type": mime, "data": encoded,
                }})
            else:
                blocks.append({"type": "image_url", "image_url": {"url": url}})
    return blocks


def request_ai(client, endpoint, key, model, protocol, instructions, content, *, extra=None):
    base = endpoint.rstrip("/")
    for suffix in AI_PATHS.values():
        if base.endswith(suffix) and urlsplit(base).path.endswith(suffix):
            base = base[:-len(suffix)]
            break
    if not urlsplit(base).path:
        base += "/v1"
    headers = {"Authorization": f"Bearer {key}"}
    body = {"model": model}
    if protocol == "responses":
        body.update(instructions=instructions, input=[{"role": "user", "content": content}],
                    store=False)
    elif protocol == "chat_completions":
        body.update(messages=[{"role": "system", "content": instructions},
                              {"role": "user", "content": render_content(content, protocol)}])
        if all(block["type"] == "input_text" for block in content):
            body["messages"][1]["content"] = "".join(block["text"] for block in content)
        body.update(extra or {})
    else:
        headers = {"x-api-key": key, "anthropic-version": "2023-06-01"}
        body.update(system=instructions, max_tokens=2048,
                    messages=[{"role": "user", "content": render_content(content, protocol)}])
    response = client.post(base + AI_PATHS[protocol], headers=headers, json=body)
    response.raise_for_status()
    data = response.json()
    if protocol == "responses":
        if data.get("status") in {"failed", "incomplete", "cancelled"}:
            raise ValueError("Incomplete response")
        if isinstance(data.get("output_text"), str):
            return data["output_text"]
        blocks = [block for item in data.get("output", ()) if item.get("type") == "message"
                  for block in item.get("content", ())]
        return "".join(block["text"] for block in blocks if block.get("type") == "output_text")
    if protocol == "chat_completions":
        return data["choices"][0]["message"]["content"]
    return "".join(block["text"] for block in data["content"] if block.get("type") == "text")


def choice_letters(question, answer):
    allowed = set(question.get("image_choice_labels", ()))
    if not isinstance(answer, str):
        return ""
    answer = answer.strip().upper()
    if not re.fullmatch(r"[A-Z]+(?:[\s,，、]+[A-Z]+)*", answer):
        return ""
    letters = re.sub(r"[\s,，、]+", "", answer)
    if any(letter not in allowed for letter in letters) or len(set(letters)) != len(letters):
        return ""
    if question["type"] == "single" and len(letters) != 1:
        return ""
    if question["type"] == "multiple" and len(letters) < 2:
        return ""
    return "".join(sorted(letters))


def answer_instructions(question, has_images):
    kind = question["type"]
    if kind in {"single", "multiple"}:
        count = "exactly one" if kind == "single" else "all correct"
        target = "option letters, one per array item" if has_images else "exact option texts"
        task = f"Select {count} and return {target}."
    elif kind == "judgement":
        task = 'Return one item: "true" or "false".'
    elif kind == "completion":
        task = "Return one string for each blank, in order."
    else:
        task = "Return one concise answer in the language of the question."
    return ('Respond only with a JSON object {"Answer": ["..."]}. ' + task
            + ' If there is not enough information, return {"Answer": []}.')


def parse_ai_answer(text, question, has_images):
    if not isinstance(text, str):
        return None
    fence = re.fullmatch(r"\s*```(?:json)?\s*(.*?)\s*```\s*", text, re.I | re.S)
    try:
        answer = json.loads(fence[1] if fence else text)["Answer"]
    except (KeyError, TypeError, ValueError):
        return None
    items = [answer] if isinstance(answer, str) else answer
    if not isinstance(items, list) or not items or any(not isinstance(x, str) or not x.strip() for x in items):
        return None
    if question["type"] == "single" and len(items) != 1:
        return None
    if question["type"] == "completion" and question.get("blank_count") and len(items) != question["blank_count"]:
        return None
    result = "\n".join(item.strip() for item in items)
    if has_images and question["type"] in {"single", "multiple"}:
        return choice_letters(question, result) or None
    return result
