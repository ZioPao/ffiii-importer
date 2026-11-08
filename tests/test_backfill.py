from __future__ import annotations

from datetime import date
from typing import Any

from ffiii_importer.backfill import runner as backfill_runner
from ffiii_importer.config.models import AppSettings, FireflyConfig, OllamaConfig


class FakeFireflyClient:
    instances: list[FakeFireflyClient] = []

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        self.updated: list[tuple[str, dict]] = []
        FakeFireflyClient.instances.append(self)

    def __enter__(self) -> FakeFireflyClient:
        return self

    def __exit__(self, *args: Any) -> None:
        return None

    def get_account_transactions(self, account_id: str, start: str, end: str) -> list[dict]:
        return [
            {
                "id": "10",
                "attributes": {
                    "transactions": [
                        {
                            "transaction_journal_id": "20",
                            "type": "withdrawal",
                            "date": "2026-01-02T00:00:00+00:00",
                            "amount": "10.00",
                            "description": "TPV Q8 300557",
                            "source_id": "48",
                            "destination_id": "5",
                            "category_id": "1",
                            "budget_id": "2",
                            "currency_code": "EUR",
                            "notes": None,
                            "tags": ["fuel"],
                            "external_id": "fp",
                            "reconciled": False,
                        }
                    ]
                },
            }
        ]

    def update_transaction(self, group_id: str, payload: dict) -> dict:
        self.updated.append((group_id, payload))
        return {}


class FakeDescriptionRewriter:
    def __init__(self, *args: Any, **kwargs: Any) -> None:
        pass

    def rewrite(self, description: str, **kwargs: Any) -> str:
        return "Q8 - fuel"


def _settings() -> AppSettings:
    return AppSettings(
        firefly=FireflyConfig(url="https://firefly.example.com", token="token"),
        ollama=OllamaConfig(model="test-model"),
    )


def test_run_backfill_updates_matching_transactions(monkeypatch) -> None:
    FakeFireflyClient.instances.clear()
    monkeypatch.setattr(backfill_runner, "FireflyClient", FakeFireflyClient)
    monkeypatch.setattr(backfill_runner, "DescriptionRewriter", FakeDescriptionRewriter)

    stats = backfill_runner.run_backfill(
        _settings(),
        "48",
        date(2026, 1, 1),
        date(2026, 1, 31),
        progress_enabled=False,
    )

    assert stats.updated == 1
    assert stats.failed == 0
    client = FakeFireflyClient.instances[0]
    assert client.updated[0][0] == "10"
    assert client.updated[0][1]["transactions"][0]["description"] == "Q8 - fuel"


def test_run_backfill_dry_run_does_not_write(monkeypatch) -> None:
    FakeFireflyClient.instances.clear()
    monkeypatch.setattr(backfill_runner, "FireflyClient", FakeFireflyClient)
    monkeypatch.setattr(backfill_runner, "DescriptionRewriter", FakeDescriptionRewriter)

    stats = backfill_runner.run_backfill(
        _settings(),
        "48",
        date(2026, 1, 1),
        date(2026, 1, 31),
        dry_run=True,
        progress_enabled=False,
    )

    assert stats.dry_run == 1
    assert stats.updated == 0
    assert FakeFireflyClient.instances[0].updated == []
