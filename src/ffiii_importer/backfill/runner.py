from __future__ import annotations

import logging
from datetime import date

import httpx
from rich.console import Console
from rich.progress import BarColumn, MofNCompleteColumn, Progress, SpinnerColumn, TextColumn
from rich.table import Table

from ..config.models import AppSettings
from ..firefly.client import FireflyClient
from ..firefly.service import build_transaction_group_update
from ..ollama.describer import DescriptionRewriter

console = Console()
log = logging.getLogger("ffiii_importer")


class BackfillStats:
    def __init__(self) -> None:
        self.total_splits = 0
        self.updated = 0
        self.unchanged = 0
        self.skipped = 0
        self.failed = 0
        self.dry_run = 0

    def print_summary(self) -> None:
        table = Table(title="Description Backfill Summary", show_header=False)
        table.add_column("", style="bold")
        table.add_column("")
        table.add_row("Transaction splits scanned", str(self.total_splits))
        table.add_row("Descriptions updated", f"[green]{self.updated}[/]")
        table.add_row("Dry run (not pushed)", f"[cyan]{self.dry_run}[/]")
        table.add_row("Unchanged", f"[dim]{self.unchanged}[/]")
        table.add_row("Skipped (not imported by this tool)", f"[yellow]{self.skipped}[/]")
        table.add_row("Failed", f"[red]{self.failed}[/]")
        console.print(table)


def _split_matches_account(split: dict, account_id: str) -> bool:
    source_id = str(split.get("source_id") or "")
    dest_id = str(split.get("destination_id") or "")
    return account_id in (source_id, dest_id)


def run_backfill(
    settings: AppSettings,
    account_id: str,
    start: date,
    end: date,
    dry_run: bool = False,
    include_all: bool = False,
    progress_enabled: bool = True,
) -> BackfillStats:
    """Rewrite descriptions of existing Firefly transactions in a date range.

    By default only splits with an ``external_id`` (i.e. imported by this tool)
    are touched. Pass ``include_all=True`` to rewrite manually entered transactions too.
    """
    stats = BackfillStats()
    rewriter = DescriptionRewriter(settings.ollama, settings.import_.description_max_length)

    with FireflyClient(
        settings.firefly.url,
        settings.firefly.token,
        settings.firefly.timeout_seconds,
    ) as firefly:
        groups = firefly.get_account_transactions(account_id, start.isoformat(), end.isoformat())

        # Firefly may return entries outside the requested window; hard-filter here.
        start_iso = start.isoformat()
        end_iso = end.isoformat()
        groups = [
            group
            for group in groups
            if any(
                start_iso <= (split.get("date") or "")[:10] <= end_iso
                for split in group.get("attributes", {}).get("transactions", [])
            )
        ]

        with Progress(
            SpinnerColumn(),
            TextColumn("[progress.description]{task.description}"),
            BarColumn(),
            MofNCompleteColumn(),
            console=console,
            disable=not progress_enabled or settings.ollama.verbose,
        ) as progress:
            task = progress.add_task("Rewriting descriptions...", total=len(groups))

            for group in groups:
                progress.advance(task)
                group_id = str(group.get("id") or "")
                attrs = group.get("attributes", {})
                splits = attrs.get("transactions", [])
                if not group_id or not splits:
                    continue

                new_descriptions: dict[int, str] = {}
                for index, split in enumerate(splits):
                    split_date = (split.get("date") or "")[:10]
                    if not (start_iso <= split_date <= end_iso):
                        continue

                    stats.total_splits += 1
                    if not _split_matches_account(split, account_id):
                        continue

                    raw = (split.get("description") or "").strip()
                    if not raw:
                        continue

                    if not include_all and not split.get("external_id"):
                        stats.skipped += 1
                        continue

                    new_description = rewriter.rewrite(
                        raw,
                        notes=split.get("notes"),
                        amount=split.get("amount"),
                        date=split.get("date"),
                    )
                    if not new_description or new_description == raw:
                        stats.unchanged += 1
                        continue

                    new_descriptions[index] = new_description
                    if dry_run:
                        console.print(
                            f"  [cyan]DRY[/] {split.get('date', '')[:10]} | "
                            f"{split.get('amount', '?'):>10} | "
                            f"{raw[:50]} → [cyan]{new_description}[/]"
                        )
                        stats.dry_run += 1

                if not new_descriptions or dry_run:
                    continue

                try:
                    payload = build_transaction_group_update(group, new_descriptions)
                    firefly.update_transaction(group_id, payload)
                    stats.updated += len(new_descriptions)
                    for index, new_description in new_descriptions.items():
                        old = splits[index].get("description", "")
                        log.info(
                            "Backfilled description | group=%s | %s -> %s",
                            group_id,
                            old,
                            new_description,
                        )
                except httpx.HTTPStatusError as exc:
                    stats.failed += len(new_descriptions)
                    console.print(
                        f"  [red]FAIL[/] group {group_id} — "
                        f"HTTP {exc.response.status_code}: {exc.response.text[:120]}"
                    )
                    log.error(
                        "Backfill failed | group=%s | HTTP %s: %s",
                        group_id,
                        exc.response.status_code,
                        exc.response.text[:200],
                    )

    return stats
