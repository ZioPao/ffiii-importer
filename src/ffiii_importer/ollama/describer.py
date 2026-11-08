from __future__ import annotations

import json

import ollama
from pydantic import BaseModel

from ..config.models import OllamaConfig
from ..descriptions import finalize_description
from .json_parser import extract_json


class _DescriptionResult(BaseModel):
    merchant: str | None = None
    description: str | None = None


_SYSTEM_TEMPLATE = """\
You rewrite raw bank transaction descriptions into concise, human-readable titles.
Rules:
- The "merchant" field is the clean counterparty or merchant name (for example "Wolt", "Q8", \
"Amazon Prime"). Strip card numbers, terminal IDs, dates, locations and processing codes.
- The "description" field is a short title written in English, regardless of the input language, \
ideally in the form "Merchant - purpose" (for example "Wolt - food delivery", "Q8 - fuel"). \
Keep it under {max_description_length} characters.
- Never include card numbers, terminal IDs, dates, "Op. ..." codes, or bank jargon.
- Do not invent a merchant or purpose that is not supported by the input. If unsure, return null.
- Your final answer MUST be a single JSON object. No extra text after the JSON.
"""

_USER_TEMPLATE = """\
Raw bank description: "{description}"
Transaction notes: "{notes}"
Transaction date: {date}
Amount: {amount}

Respond with a single JSON object:
{{
  "merchant": "<clean merchant name, or null>",
  "description": "<concise English title, or null>"
}}"""


class DescriptionRewriter:
    """Focused LLM call used by the backfill command (no re-categorization)."""

    def __init__(self, config: OllamaConfig, max_length: int = 80) -> None:
        self._config = config
        self._max_length = max_length
        self._client = ollama.Client(host=config.url, timeout=config.timeout_seconds)
        self._system_prompt = _SYSTEM_TEMPLATE.format(max_description_length=max_length)

    def rewrite(
        self,
        description: str,
        notes: str | None = None,
        amount: str | None = None,
        date: str | None = None,
    ) -> str:
        user_msg = _USER_TEMPLATE.format(
            description=description,
            notes=notes or "(none)",
            date=date or "(unknown)",
            amount=amount or "(unknown)",
        )

        options: dict = {"temperature": 0.1}
        if self._config.is_thinking_model:
            options["temperature"] = 0

        chat_kwargs: dict = {
            "model": self._config.model,
            "messages": [
                {"role": "system", "content": self._system_prompt},
                {"role": "user", "content": user_msg},
            ],
            "options": options,
        }
        if not self._config.is_thinking_model:
            chat_kwargs["format"] = "json"

        try:
            raw_text = ""
            for chunk in self._client.chat(**chat_kwargs, stream=True):
                raw_text += chunk.message.content or ""
                if len(raw_text) > 4_000:
                    break
        except Exception:
            return finalize_description(None, None, description, self._max_length)

        try:
            result = _DescriptionResult.model_validate_json(extract_json(raw_text))
        except (json.JSONDecodeError, ValueError):
            return finalize_description(None, None, description, self._max_length)

        return finalize_description(
            result.description,
            result.merchant,
            description,
            self._max_length,
        )
