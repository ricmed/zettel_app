"""Install the hub on this replica, or show the local epoch."""

from __future__ import annotations

from typing import Annotated

import typer

from zettel.cli.app import app, console
from zettel.cli.deps import get_db, load_deps
from zettel.cli.options import ConfigOption


@app.command(name="db-sync")
def db_sync(
    config: ConfigOption = None,
    from_hub: Annotated[
        bool,
        typer.Option(
            "--from-hub",
            help="Baixa o banco, o Chroma e o vault do hub e instala sem reembutir",
        ),
    ] = False,
) -> None:
    """Mostra a época ou instala a cópia do hub nesta réplica."""
    cfg = load_deps(config)
    if from_hub:
        from zettel.db_sync.bootstrap import BootstrapError, run_from_hub

        try:
            epoch = run_from_hub(cfg)
        except BootstrapError as exc:
            console.print(f"[red]{exc}[/red]")
            raise typer.Exit(1) from exc
        console.print(f"[green]Igual ao hub.[/green] sync_epoch: {epoch}")
        return

    db = get_db(cfg)
    try:
        from zettel.sync_epoch import ensure_sync_identity

        device, epoch = ensure_sync_identity(db)
        console.print(f"device_id: {device}")
        console.print(f"sync_epoch: {epoch}")
    finally:
        db.close()
