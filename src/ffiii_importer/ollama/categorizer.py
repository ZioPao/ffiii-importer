from __future__ import annotations

import json

import ollama
from pydantic import ValidationError

from ..config.models import OllamaConfig
from ..csv_reader.models import RawTransaction
from .json_parser import extract_json
from .models import LLMCategorizationResult

# Backwards-compatible alias kept for the scripts under samples/.
_extract_json = extract_json

_FALLBACK = LLMCategorizationResult(
    category=None,
    budget=None,
    tags=[],
    destination_account=None,
    confidence=0.0,
)

_SYSTEM_TEMPLATE = """\
You are a financial transaction categorizer for a personal finance application.
Your job is to assign a category, optionally a budget, zero or more tags, a destination account, \
and a clean, human-readable description to a bank transaction based on its description, notes, \
date, and amount.

Rules:
- The "category" field MUST be exactly one of the category names listed below. If nothing fits well, use "Various".
- The "budget" field MUST be exactly one of the budget names listed below. If nothing fits well, use "Various". If there are no budgets listed, or if the transaction amount is positive (income/deposit), use null.
- The "tags" field MUST be a JSON array of zero or more tag names from the list below. Only include tags that clearly apply. Use an empty array if none fit.
- The "destination_account" field MUST be exactly one of the expense account names listed below, chosen based on the merchant or purpose of the transaction. If no account fits well, use "Cash".
- The "merchant" field is the clean counterparty or merchant name (for example "Wolt", "Q8", "Amazon Prime"). \
Strip card numbers, terminal IDs, dates, locations and processing codes. Use null if you cannot tell.
- The "description" field is a concise, human-readable transaction title written in English, regardless of the \
input language. Prefer the form "Merchant - purpose" (for example "Wolt - food delivery", "Q8 - fuel"). \
Never include card numbers, terminal IDs, dates, "Op. ..." codes, or bank jargon. Keep it under \
{max_description_length} characters. If no purpose is clear, use the cleaned merchant name.
- Do not invent a merchant or purpose that is not supported by the input.
- The "confidence" field must be a float between 0.0 and 1.0.
- The "reasoning" field is a brief one-sentence explanation of your choice.
- Your final answer MUST be a single JSON object. No extra text after the JSON.

Available categories:
{categories}

Available budgets:
{budgets}

Available tags:
{tags}

Available expense accounts:
{expense_accounts}
"""

_USER_TEMPLATE = """\
Transaction description: "{description}"
Transaction notes: "{notes}"
Transaction date: {date}
Amount: {amount}{currency_part}

Respond with a single JSON object matching this schema:
{{
  "category": "<category name, or 'Various' if unsure>",
  "budget": "<budget name, or 'Various' if unsure, or null if no budgets exist>",
  "tags": ["<tag name>", ...],
  "destination_account": "<expense account name, or 'Cash' if unsure>",
  "merchant": "<clean merchant name, or null if unsure>",
  "description": "<concise English title, or null if unsure>",
  "confidence": <0.0 to 1.0>,
  "reasoning": "<one sentence>"
}}"""


class Categorizer:
    def __init__(
        self,
        config: OllamaConfig,
        categories: dict[str, str],
        budgets: dict[str, str],
        tags: dict[str, str] | None = None,
        expense_accounts: dict[str, str] | None = None,
        description_max_length: int = 80,
    ) -> None:
        self._config = config
        self._categories = categories
        self._budgets = budgets
        self._tags = tags or {}
        self._expense_accounts = expense_accounts or {}
        self._description_max_length = description_max_length
        self._client = ollama.Client(host=config.url, timeout=config.timeout_seconds)
        self._system_prompt = _SYSTEM_TEMPLATE.format(
            categories="\n".join(f"- {name}" for name in sorted(categories)) or "(none)",
            budgets="\n".join(f"- {name}" for name in sorted(budgets)) or "(none)",
            tags="\n".join(f"- {name}" for name in sorted(self._tags)) or "(none)",
            expense_accounts="\n".join(f"- {name}" for name in sorted(self._expense_accounts)) or "(none)",
            max_description_length=description_max_length,
        )
        if config.notes:
            self._system_prompt += f"\nAdditional context:\n{config.notes}\n"

    def categorize(self, txn: RawTransaction) -> LLMCategorizationResult:
        currency_part = f" {txn.currency}" if txn.currency else ""
        user_msg = _USER_TEMPLATE.format(
            description=txn.description,
            notes=txn.notes or "(none)",
            date=txn.date.isoformat(),
            amount=txn.amount,
            currency_part=currency_part,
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

        if self._config.verbose:
            print(f"\n[LLM] {txn.description[:60]}", flush=True)

        try:
            raw_text = ""
            for chunk in self._client.chat(**chat_kwargs, stream=True):
                token = chunk.message.content or ""
                raw_text += token
                if self._config.verbose:
                    print(token, end="", flush=True)
                if len(raw_text) > 8_000:
                    print("\n[LLM] truncated at 8000 chars", flush=True)
                    return _FALLBACK
            if self._config.verbose:
                print(flush=True)
        except Exception as exc:
            print(f"\n[LLM] error: {exc}", flush=True)
            return _FALLBACK

        json_text = extract_json(raw_text)

        try:
            result = LLMCategorizationResult.model_validate_json(json_text)
        except (ValidationError, json.JSONDecodeError) as exc:
            print(f"\n[LLM] parse failed: {exc}\nraw: {raw_text[:300]}", flush=True)
            return _FALLBACK

        if result.category and result.category not in self._categories:
            result = result.model_copy(update={"category": None, "confidence": 0.0})
        if result.budget and result.budget not in self._budgets:
            result = result.model_copy(update={"budget": None})
        if result.tags:
            valid_tags = [t for t in result.tags if t in self._tags]
            if valid_tags != result.tags:
                result = result.model_copy(update={"tags": valid_tags})
        if result.destination_account and result.destination_account not in self._expense_accounts:
            result = result.model_copy(update={"destination_account": None})

        return result
