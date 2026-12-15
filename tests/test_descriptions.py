from __future__ import annotations

from datetime import date
from decimal import Decimal

from ffiii_importer.csv_reader.models import RawTransaction
from ffiii_importer.descriptions import (
    clean_description,
    fallback_description,
    finalize_description,
)
from ffiii_importer.firefly.service import build_payload, build_transaction_group_update


def _txn(
    description: str = "TPV Q8 300557 PULVERMUEHL 30.09",
    amount: str = "-50.44",
) -> RawTransaction:
    return RawTransaction(
        date=date(2026, 10, 2),
        description=description,
        amount=Decimal(amount),
        source_account_id="48",
        fingerprint="fingerprint-unchanged",
    )


def test_fallback_strips_common_bank_noise() -> None:
    out = fallback_description(
        "Pagamento E-Commerce PAYPAL *WOLT 30/10/2026 18.27 4029357733 Op. 686717"
    )
    assert "Wolt" in out
    assert "PAYPAL" not in out.upper()
    assert "4029357733" not in out
    assert "686717" not in out


def test_fallback_strips_terminal_and_date_noise() -> None:
    out = fallback_description("TPV Q8 300557 PULVERMUEHL 30.09")
    assert "Q8" in out
    assert "TPV" not in out.upper()
    assert "300557" not in out


def test_fallback_preserves_already_clean_names() -> None:
    assert fallback_description("JAO SA") == "JAO SA"
    assert fallback_description("Canone carta Annuale") == "Canone carta Annuale"


def test_clean_description_truncates_on_word_boundary() -> None:
    out = clean_description("Amazon Prime subscription renewal", max_length=20)
    assert out == "Amazon Prime"
    assert len(out) <= 20


def test_clean_description_falls_back_when_empty() -> None:
    assert clean_description(None, 80, fallback="fallback") == "fallback"
    assert clean_description("  ", 80, fallback="fallback") == "fallback"


def test_finalize_prefers_llm_description_then_merchant_then_fallback() -> None:
    raw = "TPV Q8 300557 PULVERMUEHL 30.09"
    assert finalize_description("Q8 - fuel", "Q8", raw, 80) == "Q8 - fuel"
    assert finalize_description(None, "Q8", raw, 80) == "Q8"
    assert "Q8" in finalize_description(None, None, raw, 80)


def test_build_payload_uses_override_and_preserves_original_in_notes() -> None:
    txn = _txn()
    payload = build_payload(
        txn,
        category_name="Fuel",
        budget_name=None,
        description_override="Q8 - fuel",
        keep_original_in_notes=True,
    )
    split = payload["transactions"][0]
    assert split["description"] == "Q8 - fuel"
    assert split["notes"] == f"Original: {txn.description}"
    # The fingerprint is still stored on external_id, so dedup is unaffected.
    assert split["external_id"] == txn.fingerprint


def test_build_payload_without_override_keeps_raw_description() -> None:
    txn = _txn()
    payload = build_payload(txn, category_name="Fuel", budget_name=None)
    split = payload["transactions"][0]
    assert split["description"] == txn.description
    assert "notes" not in split


def test_build_transaction_group_update_preserves_fields() -> None:
    group = {
        "id": "123",
        "attributes": {
            "transactions": [
                {
                    "transaction_journal_id": "456",
                    "type": "withdrawal",
                    "date": "2026-10-02T00:00:00+00:00",
                    "amount": "50.44",
                    "description": "TPV Q8 300557",
                    "source_id": "48",
                    "destination_id": "99",
                    "category_id": "7",
                    "budget_id": "3",
                    "currency_code": "EUR",
                    "notes": "raw",
                    "tags": ["fuel"],
                    "external_id": "fingerprint",
                    "reconciled": False,
                }
            ]
        },
    }

    payload = build_transaction_group_update(group, {0: "Q8 - fuel"})
    split = payload["transactions"][0]
    assert split["description"] == "Q8 - fuel"
    assert split["transaction_journal_id"] == 456
    assert split["source_id"] == 48
    assert split["destination_id"] == 99
    assert split["category_id"] == 7
    assert split["budget_id"] == 3
    assert split["tags"] == ["fuel"]
    assert split["external_id"] == "fingerprint"
