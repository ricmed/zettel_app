"""Snapshot adoption between instances. The restored database is the truth."""

from __future__ import annotations

from pathlib import Path
from typing import Annotated

import typer

from zettel.cli.app import app, console
from zettel.cli.deps import get_db, load_deps
from zettel.cli.options import ConfigOption


@app.command(name="db-sync")
def db_sync(
    config: ConfigOption = None,
    seed_from: Annotated[
        str | None,
        typer.Option(
            "--seed-from",
            help="Adota o snapshot desta URL ou arquivo e reconstroi o Chroma local",
        ),
    ] = None,
    export: Annotated[
        str | None,
        typer.Option(
            "--export",
            help="Grava um snapshot consistente do state.db neste caminho",
        ),
    ] = None,
) -> None:
    """Mostra a epoca ou troca o banco local por um snapshot."""
    cfg = load_deps(config)
    if seed_from and export:
        console.print("[red]Use só --seed-from ou só --export.[/red]")
        raise typer.Exit(2)

    if seed_from:
        db = get_db(cfg)
        db.close()
        from zettel.sync_epoch import adopt_snapshot

        try:
            epoch, warning = adopt_snapshot(cfg, seed_from)
        except FileNotFoundError as exc:
            console.print(f"[red]{exc}[/red]")
            raise typer.Exit(1) from exc
        console.print(f"[green]Banco adotado.[/green] sync_epoch: {epoch}")
        if warning:
            console.print(f"[yellow]{warning}[/yellow]")
        return

    db = get_db(cfg)
    try:
        from zettel.sync_epoch import ensure_sync_identity, export_snapshot

        if export:
            export_snapshot(db, Path(export))
            _device, epoch = ensure_sync_identity(db)
            console.print(f"[green]Snapshot gravado:[/green] {export}")
            console.print(f"sync_epoch: {epoch}")
            return
        device, epoch = ensure_sync_identity(db)
        console.print(f"device_id: {device}")
        console.print(f"sync_epoch: {epoch}")
    finally:
        db.close()
