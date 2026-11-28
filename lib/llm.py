"""A small OpenAI-compatible client over httpx.

Settings are read at call time: `config.LLM_API_KEY`, `config.OPENAI_MODEL`,
`config.OPENAI_BASE_URL`. With no key every function raises `LLMUnavailable`, so
callers can fall back to rule-based behaviour. Any other failure (timeout,
non-200 reply, unreadable JSON) raises `LLMError`. The key is never logged or
put into an error message.

`file` is always `{"bytes": bytes, "mime": str, "filename": str}`.
"""
from __future__ import annotations

import base64
import json
import logging
import os
from typing import Optional

import httpx

from lib import config

logger = logging.getLogger(__name__)


class LLMError(Exception):
    """The model call failed. The message is safe to show or log."""


class LLMUnavailable(LLMError):
    """No API key is configured."""


class LLMBadResponse(LLMError):
    """The model replied, but not with what was asked for (for example not JSON)."""


class LLMRejected(LLMError):
    """The API refused the request itself (HTTP 400), for example an unsupported parameter."""

    def __init__(self, message: str, detail: str = "") -> None:
        super().__init__(message)
        self.detail = detail


#: Tests set this to an `httpx.MockTransport` so nothing touches the network.
_transport: Optional[httpx.BaseTransport] = None

_IMAGE_MAGIC = (
    (b"\x89PNG\r\n\x1a\n", "image/png"),
    (b"\xff\xd8\xff", "image/jpeg"),
    (b"GIF87a", "image/gif"),
    (b"GIF89a", "image/gif"),
)


def _key() -> str:
    key = (config.LLM_API_KEY or "").strip()
    if not key:
        raise LLMUnavailable("no LLM key configured")
    return key


def _scrub(text: str, key: str) -> str:
    """Keep the key out of anything we raise, even if a server echoes it back."""
    return text.replace(key, "[key hidden]") if key else text


def _image_mime(file: dict) -> str:
    data = file.get("bytes") or b""
    for magic, mime in _IMAGE_MAGIC:
        if data.startswith(magic):
            return mime
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    mime = (file.get("mime") or "").lower()
    if mime.startswith("image/"):
        return mime
    raise LLMError("only image files can be attached to a model request")


def _post(path: str, *, timeout: float, **kwargs) -> httpx.Response:
    key = _key()
    url = f"{config.OPENAI_BASE_URL}{path}"
    try:
        with httpx.Client(timeout=timeout, transport=_transport) as client:
            response = client.post(url, headers={"Authorization": f"Bearer {key}"}, **kwargs)
    except httpx.TimeoutException as exc:
        raise LLMError(f"the model did not answer within {timeout:g} seconds") from exc
    except httpx.HTTPError as exc:
        raise LLMError(_scrub(f"could not reach the model: {type(exc).__name__}: {exc}", key)) from exc
    if response.status_code != 200:
        detail = _scrub(response.text[:300], key)
        message = f"the model replied with HTTP {response.status_code}: {detail}"
        if response.status_code == 400:
            raise LLMRejected(message, detail)
        raise LLMError(message)
    return response


#: Tuning parameters sent with every chat request when the model accepts them.
#: `reasoning_effort: none` is what current OpenAI models need for function
#: calling over Chat Completions; older models refuse it and want `temperature`
#: instead. A parameter a model refuses is dropped for that model and remembered.
_TUNING = {"reasoning_effort": "none", "temperature": 0}
_refused: dict[str, set[str]] = {}


def _complete(body: dict, *, timeout: float) -> dict:
    """POST one chat completion and return the assistant message."""
    model = config.OPENAI_MODEL
    for _ in range(len(_TUNING) + 1):
        tuning = {name: value for name, value in _TUNING.items() if name not in _refused.get(model, set())}
        try:
            response = _post("/chat/completions", timeout=timeout, json={"model": model, **tuning, **body})
        except LLMRejected as exc:
            refused = next((name for name in tuning if name in exc.detail), None)
            if refused is None:
                raise
            _refused.setdefault(model, set()).add(refused)
            logger.info("Model %s does not accept '%s'; sending requests without it", model, refused)
            continue
        try:
            message = response.json()["choices"][0]["message"]
        except (ValueError, KeyError, IndexError, TypeError) as exc:
            raise LLMBadResponse("the model reply was not in the expected shape") from exc
        if not isinstance(message, dict):
            raise LLMBadResponse("the model reply was not in the expected shape")
        return message
    raise LLMError("the model refused every request variant")  # pragma: no cover - loop always returns or raises


def _chat(messages: list, *, timeout: float, json_mode: bool) -> str:
    body: dict = {"messages": messages}
    if json_mode:
        body["response_format"] = {"type": "json_object"}
    content = _complete(body, timeout=timeout).get("content")
    if not isinstance(content, str) or not content.strip():
        raise LLMBadResponse("the model reply was empty")
    return content


def chat_with_tools(messages: list, tools: list, *, timeout: float = 20) -> dict:
    """One step of a tool-calling conversation.

    Returns `{"content": str, "tool_calls": [{"id", "name", "arguments": dict}], "raw": dict}`.
    `raw` is the assistant message as the API sent it: append it to `messages`,
    then one `{"role": "tool", "tool_call_id", "content"}` per call, and call again.
    """
    _key()
    message = _complete({"messages": messages, "tools": tools}, timeout=timeout)
    calls = []
    for call in message.get("tool_calls") or []:
        try:
            name = call["function"]["name"]
            raw = call["function"].get("arguments") or "{}"
            arguments = json.loads(raw) if isinstance(raw, str) else raw
            call_id = call["id"]
        except (KeyError, TypeError, ValueError) as exc:
            raise LLMBadResponse("the model asked for a tool in a form that could not be read") from exc
        if not isinstance(arguments, dict) or not isinstance(name, str) or not isinstance(call_id, str):
            raise LLMBadResponse("the model asked for a tool in a form that could not be read")
        calls.append({"id": call_id, "name": name, "arguments": arguments})
    content = message.get("content")
    return {"content": content if isinstance(content, str) else "", "tool_calls": calls, "raw": message}


def _messages(prompt: str, system: Optional[str], file: Optional[dict]) -> list:
    messages: list = []
    if system:
        messages.append({"role": "system", "content": system})
    if file is None:
        messages.append({"role": "user", "content": prompt})
        return messages
    data = file.get("bytes") or b""
    if not data:
        raise LLMError("the attached file is empty")
    data_url = f"data:{_image_mime(file)};base64,{base64.b64encode(data).decode('ascii')}"
    messages.append(
        {
            "role": "user",
            "content": [
                {"type": "text", "text": prompt},
                {"type": "image_url", "image_url": {"url": data_url}},
            ],
        }
    )
    return messages


def _parse_json_object(content: str) -> dict:
    text = content.strip()
    if text.startswith("```"):  # some models wrap JSON in a code fence
        text = text.strip("`")
        if text[:4].lower() == "json":
            text = text[4:]
        text = text.strip()
    try:
        value = json.loads(text)
    except ValueError as exc:
        raise LLMBadResponse(f"the model did not return valid JSON ({exc})") from exc
    if not isinstance(value, dict):
        raise LLMBadResponse("the model returned JSON that is not an object")
    return value


def complete_json(
    prompt: str,
    *,
    system: Optional[str] = None,
    file: Optional[dict] = None,
    timeout: float = 30,
) -> dict:
    """Ask for a JSON object. An image `file` is sent inline as a data URL."""
    _key()  # fail fast, before any work, when no key is set
    content = _chat(_messages(prompt, system, file), timeout=timeout, json_mode=True)
    return _parse_json_object(content)


def complete_text(prompt: str, *, system: Optional[str] = None, timeout: float = 20) -> str:
    """Ask for plain text."""
    _key()
    return _chat(_messages(prompt, system, None), timeout=timeout, json_mode=False).strip()


_AUDIO_EXTENSIONS = {
    "audio/mpeg": "mp3",
    "audio/mp3": "mp3",
    "audio/mp4": "m4a",
    "audio/x-m4a": "m4a",
    "audio/m4a": "m4a",
    "audio/aac": "aac",
    "audio/wav": "wav",
    "audio/x-wav": "wav",
    "audio/webm": "webm",
    "audio/ogg": "ogg",
}


def transcribe(audio: bytes, mime: str) -> str:
    """Speech to text. The model name comes from `OPENAI_TRANSCRIBE_MODEL` (default gpt-transcribe)."""
    _key()
    if not audio:
        raise LLMError("the audio clip is empty")
    mime = (mime or "application/octet-stream").split(";")[0].strip().lower()
    filename = f"voice.{_AUDIO_EXTENSIONS.get(mime, 'm4a')}"
    model = os.getenv("OPENAI_TRANSCRIBE_MODEL", "gpt-transcribe")
    response = _post(
        "/audio/transcriptions",
        timeout=45,
        data={"model": model, "response_format": "json"},
        files={"file": (filename, audio, mime)},
    )
    try:
        text = response.json()["text"]
    except (ValueError, KeyError, TypeError) as exc:
        raise LLMBadResponse("the transcription reply was not in the expected shape") from exc
    if not isinstance(text, str):
        raise LLMBadResponse("the transcription reply had no text")
    return text.strip()
