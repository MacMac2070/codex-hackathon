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
import os
from typing import Optional

import httpx

from lib import config


class LLMError(Exception):
    """The model call failed. The message is safe to show or log."""


class LLMUnavailable(LLMError):
    """No API key is configured."""


class LLMBadResponse(LLMError):
    """The model replied, but not with what was asked for (for example not JSON)."""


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
        raise LLMError(f"the model replied with HTTP {response.status_code}: {detail}")
    return response


def _chat(messages: list, *, timeout: float, json_mode: bool) -> str:
    body: dict = {"model": config.OPENAI_MODEL, "messages": messages, "temperature": 0}
    if json_mode:
        body["response_format"] = {"type": "json_object"}
    response = _post("/chat/completions", timeout=timeout, json=body)
    try:
        content = response.json()["choices"][0]["message"]["content"]
    except (ValueError, KeyError, IndexError, TypeError) as exc:
        raise LLMBadResponse("the model reply was not in the expected shape") from exc
    if not isinstance(content, str) or not content.strip():
        raise LLMBadResponse("the model reply was empty")
    return content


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
    """Speech to text. The model name comes from `OPENAI_TRANSCRIBE_MODEL` (default whisper-1)."""
    _key()
    if not audio:
        raise LLMError("the audio clip is empty")
    mime = (mime or "application/octet-stream").split(";")[0].strip().lower()
    filename = f"voice.{_AUDIO_EXTENSIONS.get(mime, 'm4a')}"
    model = os.getenv("OPENAI_TRANSCRIBE_MODEL", "whisper-1")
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
