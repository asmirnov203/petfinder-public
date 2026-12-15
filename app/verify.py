"""Optional second opinion from an external vision model.

Only the two cropped animal photos are sent: no EXIF, no text from the
report, no contacts, no location. A cropped photo of an animal is not
personal data, which keeps cross-border transfer rules out of the picture.
"""
from __future__ import annotations

import base64
import io
import json
import re

import requests
from PIL import Image

import config

PROMPT = (
    "You compare two photos to help reunite a lost pet with its owner. "
    "Photo A is from the owner's 'lost' report, photo B from a 'found' report. "
    "Decide if they show the SAME individual animal (not just the same breed). "
    "Compare stable features: coat colour pattern and its exact placement, patches, "
    "facial markings, ear shape and position, eye colour, tail, size and build. "
    "Ignore background, lighting, pose, collar, dirt or wet fur, which can change. "
    'Answer only with JSON: {"verdict": "same" | "different" | "unsure", '
    '"reason_sr": "one short sentence in Serbian (Latin script) naming the decisive features", '
    '"reason_en": "the same sentence in English", "reason_ru": "the same sentence in Russian"}'
)


def _b64(path: str) -> str:
    im = Image.open(path).convert("RGB")
    im.thumbnail((768, 768))
    buf = io.BytesIO()
    im.save(buf, "JPEG", quality=88)
    return base64.b64encode(buf.getvalue()).decode()


def _parse(text: str):
    m = re.search(r"\{.*\}", text, re.S)
    if not m:
        return "unsure", ""
    try:
        d = json.loads(m.group(0))
    except json.JSONDecodeError:
        return "unsure", ""
    v = str(d.get("verdict", "unsure")).lower()
    reasons = {k: str(d.get(f"reason_{k}") or d.get("reason") or "")[:300] for k in ("sr", "en", "ru")}
    return (v if v in ("same", "different", "unsure") else "unsure"), json.dumps(reasons, ensure_ascii=False)


def compare(lost_crop: str, found_crop: str):
    """Return (verdict, reason) or None when verification is switched off or fails."""
    p = config.VERIFY_PROVIDER
    try:
        a, b = _b64(lost_crop), _b64(found_crop)
        if p == "anthropic" and config.ANTHROPIC_API_KEY:
            r = requests.post(
                "https://api.anthropic.com/v1/messages",
                headers={"x-api-key": config.ANTHROPIC_API_KEY, "anthropic-version": "2023-06-01"},
                json={
                    "model": config.VERIFY_MODEL or "claude-haiku-5-5",
                    "max_tokens": 500,
                    "messages": [{"role": "user", "content": [
                        {"type": "text", "text": "Photo A:"},
                        {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": a}},
                        {"type": "text", "text": "Photo B:"},
                        {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": b}},
                        {"type": "text", "text": PROMPT},
                    ]}],
                },
                timeout=60,
            )
            r.raise_for_status()
            return _parse("".join(x.get("text", "") for x in r.json()["content"]))
        if p == "gemini" and config.GEMINI_API_KEY:
            model = config.VERIFY_MODEL or "gemini-3.6-flash"
            r = requests.post(
                f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent",
                headers={"x-goog-api-key": config.GEMINI_API_KEY},  # not in the URL: errors print the URL
                json={"contents": [{"parts": [
                    {"text": "Photo A:"}, {"inline_data": {"mime_type": "image/jpeg", "data": a}},
                    {"text": "Photo B:"}, {"inline_data": {"mime_type": "image/jpeg", "data": b}},
                    {"text": PROMPT},
                ]}]},
                timeout=60,
            )
            r.raise_for_status()
            return _parse(r.json()["candidates"][0]["content"]["parts"][0]["text"])
        if p == "openai" and config.OPENAI_API_KEY and config.VERIFY_MODEL:
            r = requests.post(
                "https://api.openai.com/v1/chat/completions",
                headers={"Authorization": f"Bearer {config.OPENAI_API_KEY}"},
                json={"model": config.VERIFY_MODEL, "messages": [{"role": "user", "content": [
                    {"type": "text", "text": "Photo A:"},
                    {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{a}"}},
                    {"type": "text", "text": "Photo B:"},
                    {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{b}"}},
                    {"type": "text", "text": PROMPT},
                ]}]},
                timeout=60,
            )
            r.raise_for_status()
            return _parse(r.json()["choices"][0]["message"]["content"])
    except Exception as e:  # never let the optional check break matching
        status = getattr(getattr(e, "response", None), "status_code", "")
        print(f"[verify] {p} failed: {type(e).__name__} {status}", flush=True)  # no message: it may hold the URL
    return None
