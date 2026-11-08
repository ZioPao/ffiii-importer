from __future__ import annotations

import re

# Common bank-export noise. These are only used for the deterministic fallback
# (and as a safety net when the LLM returns something unusable).
_NOISE_PATTERNS = (
    re.compile(r"\bPAGAMENTO\s+(?:E-?COMMERCE|ELETTRONICO|ELETTRONICA)\b", re.IGNORECASE),
    re.compile(r"\bTPV\s+(?:PAY\s*\*?|SUMUP\s*\*?)?", re.IGNORECASE),
    re.compile(r"\bSUMUP\s*\*?", re.IGNORECASE),
    re.compile(r"\bPAYPAL\s*\*?", re.IGNORECASE),
    re.compile(r"\bADYEN\b", re.IGNORECASE),
    re.compile(r"\bOP\.?\s*\d+\b", re.IGNORECASE),
    re.compile(r"\b(?:CARTE|CARD|CB)\s*(?:N[O°]?|NO)?\s*[X*]*\d{3,}\b", re.IGNORECASE),
    # Dates and times, e.g. 30/10/2026, 06.10, 18.27
    re.compile(r"\b\d{2}[./]\d{2}(?:[./]\d{2,4})?\b"),
    # Terminal / card / reference numbers
    re.compile(r"\b\d{3,}\b"),
    # Alphanumeric reference codes such as R706571396 or BI51O3LE4
    re.compile(r"\b(?=[A-Z0-9]*\d)[A-Z0-9]{8,}\b", re.IGNORECASE),
    # IBAN-like tokens
    re.compile(r"\b[A-Z]{2}\d{2}[A-Z0-9]{10,}\b", re.IGNORECASE),
)

_WHITESPACE_RE = re.compile(r"\s+")
_QUOTES = "\"'`"


def _tidy(text: str) -> str:
    text = _WHITESPACE_RE.sub(" ", text).strip()
    return text.strip(f" {_QUOTES}-.,;:|/")


def fallback_description(raw: str) -> str:
    """Produce a readable description from a raw bank string without any LLM.

    This intentionally errs on the side of keeping text: if aggressive cleanup
    leaves nothing useful, the original (whitespace-normalized) value is used.
    """
    original = _tidy(raw)
    cleaned = original
    for pattern in _NOISE_PATTERNS:
        cleaned = pattern.sub(" ", cleaned)
    cleaned = cleaned.replace("*", " ")
    cleaned = _tidy(cleaned)

    if not cleaned:
        cleaned = original
    if not cleaned:
        return ""

    # If nothing was actually stripped, keep the original casing instead of
    # title-casing a name that was already clean (e.g. "JAO SA").
    if cleaned.lower() == original.lower():
        return original

    # Raw bank exports are usually ALL CAPS; make the fallback less shouty while
    # preserving names that intentionally use mixed case.
    if cleaned.isupper():
        cleaned = cleaned.title()
    return cleaned


def clean_description(value: str | None, max_length: int, fallback: str = "") -> str:
    """Normalize an LLM-provided description, returning ``fallback`` when unusable."""
    if not value:
        return fallback

    cleaned = _tidy(value.replace("\r", " ").replace("\n", " ").replace("\t", " "))
    if not cleaned:
        return fallback

    if max_length > 0 and len(cleaned) > max_length:
        truncated = cleaned[:max_length]
        # Prefer cutting on a word boundary rather than mid-word.
        if " " in truncated:
            truncated = truncated.rsplit(" ", 1)[0]
        cleaned = _tidy(truncated) or cleaned[:max_length].strip()

    return cleaned or fallback


def finalize_description(
    description: str | None,
    merchant: str | None,
    raw: str,
    max_length: int,
) -> str:
    """Pick the best display description: LLM title -> clean merchant -> fallback."""
    fallback = fallback_description(raw) or _tidy(raw)

    candidate = clean_description(description, max_length)
    if candidate:
        return candidate

    merchant_clean = clean_description(merchant, max_length)
    if merchant_clean:
        return merchant_clean

    return fallback[:max_length].strip() if max_length > 0 else fallback
