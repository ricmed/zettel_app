"""Tests for Syncthing artifact filtering and vault auto-sync watcher."""

from __future__ import annotations

import logging
import os
import time
from pathlib import Path

import yaml
from zettel.config import AppConfig, WebConfig, load_config
from zettel.gardener import orphan_moc_files
from zettel.library.book_file import list_source_files
from zettel.library.sources import find_surviving_source, source_note_path, source_note_paths
from zettel.new_note import next_manual_chunk_index, resolve_src_in_vault
from zettel.oplock import OperationLock, lock_path
from zettel.projects import list_projects, load_project
from zettel.purge_source import clean_wikilinks_in_vault
from zettel.retention import flush as flush_retention
from zettel.state import StateDB
from zettel.sync import run_sync_manual
from zettel.vault import (
    discard_identical_sync_conflicts,
    find_sync_conflicts,
    is_sync_artifact,
    partition_vault_notes,
    safe_update_managed_blocks,
    safe_write_note,
    vault_notes_with_malformed_blocks,
)
from zettel.vault_watch import VaultWatcher, absorb_sync_writes, snapshot_vault
from zettel.web_app import ConfigCache, WebWorker

from tests.fakes import FakeVectorIndex


def _write_md(path: Path, meta: dict, body: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fm = yaml.dump(meta, allow_unicode=True, sort_keys=False)
    path.write_text(f"---\n{fm}---\n\n{body}\n", encoding="utf-8")


def test_is_sync_artifact_matches_syncthing_files():
    assert is_sync_artifact(Path("ZTL - 01ABC - nota.sync-conflict-20261202-170000-ABCDEFG.md"))
    assert is_sync_artifact(Path("PRJ - 01ABC - mesa.sync-conflict-20261202-170000-1A2B3C4.md"))
    assert is_sync_artifact(Path(".syncthing.nota.md.tmp"))
    assert is_sync_artifact(Path("~syncthing~nota.md.tmp"))

    assert not is_sync_artifact(Path("ZTL - 01ARZ3NDEKTSV4RRFFQ69G5FAV - nota.md"))
    assert not is_sync_artifact(Path("SRC - Silva2024 - titulo.md"))
    assert not is_sync_artifact(Path("LIT - Silva2024 - p010 - topico-0001.md"))
    assert not is_sync_artifact(Path("MOC - 01ARZ3NDEKTSV4RRFFQ69G5FAV - tema.md"))
    assert not is_sync_artifact(Path("PRJ - 01ARZ3NDEKTSV4RRFFQ69G5FAV - artigo.md"))


def test_sync_manual_retention_library_and_projects_ignore_sync_conflicts(tmp_path: Path):
    vault = tmp_path / "vault"
    cfg = AppConfig(vault_path=vault, state_db_path=tmp_path / "state.db")
    for folder in ("10_Sources", "20_Literature", "30_Permanent", "40_MOCs", "50_Projetos"):
        (vault / folder).mkdir(parents=True, exist_ok=True)

    note_id = "01ARZ3NDEKTSV4RRFFQ69G5FAV"
    project_id = "01ARZ3NDEKTSV4RRFFQ69G5FAW"
    conflict_suffix = ".sync-conflict-20261202-170000-ABCDEFG"

    src_real = vault / "10_Sources" / "SRC - Silva2024 - obra.md"
    src_conflict = vault / "10_Sources" / f"SRC - Silva2024 - obra{conflict_suffix}.md"
    _write_md(
        src_real,
        {"type": "source", "source_id": "@Silva2024", "title": "Obra Real", "year": 2024},
        "# Obra Real",
    )
    _write_md(
        src_conflict,
        {"type": "source", "source_id": "@Silva2024", "title": "Conflito", "year": 2024},
        "# Conflito",
    )

    lit_real = vault / "20_Literature" / "Silva2024" / "LIT - Silva2024 - p001 - ideia-0001.md"
    lit_conflict = (
        vault
        / "20_Literature"
        / "Silva2024"
        / f"LIT - Silva2024 - p001 - ideia-0001{conflict_suffix}.md"
    )
    _write_md(
        lit_real,
        {
            "type": "literature",
            "origin": "manual",
            "source_id": "@Silva2024",
            "chunk_id": "@Silva2024::manual::0001",
            "title": "Ideia",
        },
        "## Resumo\n\nResumo real.",
    )
    _write_md(
        lit_conflict,
        {
            "type": "literature",
            "origin": "manual",
            "source_id": "@Silva2024",
            "chunk_id": "@Silva2024::manual::0001",
            "title": "Ideia Conflito",
        },
        "## Resumo\n\nResumo conflito.",
    )

    ztl_real = vault / "30_Permanent" / f"ZTL - {note_id} - nota-real.md"
    ztl_conflict = vault / "30_Permanent" / f"ZTL - {note_id} - nota-real{conflict_suffix}.md"
    _write_md(
        ztl_real,
        {"type": "permanent", "note_id": note_id, "origin": "manual", "title": "Nota Real"},
        "> **Tese**: Tese real.\n\nCorpo real.",
    )
    _write_md(
        ztl_conflict,
        {"type": "permanent", "note_id": note_id, "origin": "manual", "title": "Nota Conflito"},
        "> **Tese**: Tese conflito.\n\nCorpo conflito.",
    )

    prj_real = vault / "50_Projetos" / f"PRJ - {project_id} - mesa-real.md"
    prj_conflict = vault / "50_Projetos" / f"PRJ - {project_id} - mesa-real{conflict_suffix}.md"
    _write_md(
        prj_real,
        {"type": "project", "project_id": project_id, "title": "Mesa Real", "style": "academic"},
        "## Introdução\n\nTexto real.",
    )
    _write_md(
        prj_conflict,
        {
            "type": "project",
            "project_id": project_id,
            "title": "Mesa Conflito",
            "style": "academic",
        },
        "## Introdução\n\nTexto conflito.",
    )

    db = StateDB(cfg.state_db_path)
    try:
        stats = run_sync_manual(cfg, db, FakeVectorIndex())
        assert stats["failed"] == 0
        assert stats["failures"] == []

        note = db.get_note(note_id)
        assert note is not None
        assert "sync-conflict" not in note["path"]
        assert "Tese real." in (note["body"] or "")

        ret = flush_retention(cfg, db)
        assert ret["unmatched"] == 0

        assert list_source_files(cfg) == [src_real]
        projects = list_projects(cfg)
        assert [p.path for p in projects] == [prj_real]
        assert load_project(cfg, project_id).path == prj_real
    finally:
        db.close()


def test_vault_watcher_debounces_and_resets(tmp_path: Path):
    vault = tmp_path / "vault"
    perm = vault / "30_Permanent"
    perm.mkdir(parents=True)
    now = [0.0]
    watcher = VaultWatcher(clock=lambda: now[0])

    # Disabled when interval <= 0
    assert not watcher.check(vault, interval=0.0, debounce=15.0)

    # First check initializes baseline
    assert not watcher.check(vault, interval=10.0, debounce=15.0)

    # Syncthing artifacts and atomic .part files never trigger sync
    (perm / "ZTL - 01ABC - n.sync-conflict-20261202-170000-XYZ1234.md").write_text(
        "x", encoding="utf-8"
    )
    (perm / ".ZTL - 01ABC - n.md.part").write_text("x", encoding="utf-8")
    now[0] = 10.0
    assert not watcher.check(vault, interval=10.0, debounce=15.0)

    # Real note created -> detected at next interval, waits for debounce
    note = perm / "ZTL - 01ABC - real.md"
    note.write_text("---\ntitle: A\n---\n\nCorpo", encoding="utf-8")
    now[0] = 20.0
    assert not watcher.check(vault, interval=10.0, debounce=15.0)

    # Another edit before debounce elapses resets the quiet window
    now[0] = 30.0
    note.write_text("---\ntitle: A\n---\n\nCorpo editado", encoding="utf-8")
    assert not watcher.check(vault, interval=10.0, debounce=15.0)

    # Still within debounce from t=30
    now[0] = 40.0
    assert not watcher.check(vault, interval=10.0, debounce=15.0)

    # Quiet window elapsed (45 - 30 >= 15), even if interval < 10 since last check
    assert watcher.next_wait(interval=10.0, debounce=15.0, default=30.0) == 5.0
    now[0] = 45.0
    assert watcher.check(vault, interval=10.0, debounce=15.0)

    # Reset adopts current state as baseline and clears pending state
    watcher.reset(vault)
    now[0] = 60.0
    assert not watcher.check(vault, interval=10.0, debounce=15.0)

    # Reset with an explicit pre-sync baseline preserves edits made afterward
    pre_snapshot = snapshot_vault(vault)
    (perm / "ZTL - 01ABD - concorrente.md").write_text(
        "---\ntitle: B\n---\n\nNovo", encoding="utf-8"
    )
    watcher.reset(vault, baseline=pre_snapshot)
    now[0] = 70.0
    assert not watcher.check(vault, interval=10.0, debounce=15.0)
    now[0] = 85.0
    assert watcher.check(vault, interval=10.0, debounce=15.0)


def test_vault_watcher_ignores_mtime_touch_and_sees_a_byte_change(tmp_path: Path):
    vault = tmp_path / "vault"
    perm = vault / "30_Permanent"
    perm.mkdir(parents=True)
    note = perm / "ZTL - 01ABC - real.md"
    note.write_text("---\ntitle: A\n---\n\nCorpo\n", encoding="utf-8", newline="\n")
    now = [0.0]
    watcher = VaultWatcher(clock=lambda: now[0])
    watcher.reset(vault)

    os.utime(note, ns=(1_000_000_000, 1_000_000_000))
    now[0] = 10.0
    assert not watcher.check(vault, interval=10.0, debounce=15.0)
    now[0] = 30.0
    assert not watcher.check(vault, interval=10.0, debounce=15.0)

    note.write_text("---\ntitle: A\n---\n\nCorpo editado\n", encoding="utf-8", newline="\n")
    now[0] = 40.0
    assert not watcher.check(vault, interval=10.0, debounce=15.0)
    now[0] = 55.0
    assert watcher.check(vault, interval=10.0, debounce=15.0)


def test_sync_removes_identical_conflict_and_warns_once(tmp_path: Path, caplog):
    vault = tmp_path / "vault"
    perm = vault / "30_Permanent"
    perm.mkdir(parents=True)
    (vault / ".obsidian").mkdir()
    cfg = AppConfig(vault_path=vault, state_db_path=tmp_path / "state.db")
    note_id = "01ARZ3NDEKTSV4RRFFQ69G5FAV"
    suffix = ".sync-conflict-20261202-170000-ABCDEFG"
    text = (
        "---\n"
        "type: permanent\n"
        f"note_id: {note_id}\n"
        "origin: manual\n"
        "title: Nota\n"
        "updated_at: '2026-12-01T00:00:00-03:00'\n"
        "---\n"
        "\n"
        "Corpo.\n"
    )
    real = perm / f"ZTL - {note_id} - nota.md"
    real.write_bytes(text.encode())
    identical = perm / f"ZTL - {note_id} - nota{suffix}.md"
    identical.write_bytes(text.replace("2026-12-01", "2026-11-01").replace("\n", "\r\n").encode())
    other_id = "01ARZ3NDEKTSV4RRFFQ69G5FAW"
    other_text = text.replace(note_id, other_id).replace("title: Nota", "title: Outra")
    other = perm / f"ZTL - {other_id} - outra.md"
    other.write_bytes(other_text.encode())
    different = perm / f"ZTL - {other_id} - outra{suffix}.md"
    different.write_text(other_text + "Frase que só a cópia tem.\n", encoding="utf-8", newline="\n")
    (vault / ".obsidian" / "workspace.json").write_text("{}\n", encoding="utf-8", newline="\n")
    workspace_conflict = vault / ".obsidian" / f"workspace{suffix}.json"
    workspace_conflict.write_text('{"lado": "outro"}\n', encoding="utf-8", newline="\n")

    caplog.set_level(logging.WARNING, logger="zettel.sync")
    db = StateDB(cfg.state_db_path)
    try:
        stats = run_sync_manual(cfg, db, FakeVectorIndex())
    finally:
        db.close()

    assert stats["conflicts_removed"] == 2
    assert stats["conflicts_kept"] == 1
    assert not identical.exists()
    assert not workspace_conflict.exists()
    assert (vault / ".obsidian" / "workspace.json").is_file()
    assert different.is_file()
    assert real.is_file()
    warnings = [rec.message for rec in caplog.records if "artefato" in rec.message]
    assert warnings == [f"Sync manual: 1 artefato(s) de sincronização mantido(s): {different.name}"]
    kept = discard_identical_sync_conflicts(vault)
    assert kept["removed"] == []
    assert kept["kept"] == [different]


def test_vault_writes_on_the_sync_path_use_lf(tmp_path: Path):
    from zettel.connector.links import sync_connections_section

    path = tmp_path / "nota.md"
    safe_write_note(path, {"title": "Nota", "updated_at": "2026-01-01T00:00:00-03:00"}, "Corpo\n")
    assert b"\r\n" not in path.read_bytes()
    safe_update_managed_blocks(path, {"auto-connections": "- [[Outra]]"})
    assert b"\r\n" not in path.read_bytes()

    linked = tmp_path / "ligacoes.md"
    linked.write_text(
        "---\n"
        "title: A\n"
        "updated_at: '2026-01-01T00:00:00-03:00'\n"
        "---\n"
        "\n"
        "## Conexões\n"
        "\n"
        "- [[Velha]]\n",
        encoding="utf-8",
        newline="\n",
    )
    assert sync_connections_section(linked, ["- [[Nova]]"])
    assert b"\r\n" not in linked.read_bytes()


def test_absorb_sync_writes_keeps_external_edits_pending():
    before = {"a.md": (1, 10), "b.md": (1, 10), "gone.md": (1, 4)}
    after = {"a.md": (2, 12), "b.md": (9, 20), "c.md": (3, 8)}
    baseline = absorb_sync_writes(before, after, {"a.md"})
    assert baseline["a.md"] == (2, 12)
    assert baseline["gone.md"] == (1, 4)
    assert "b.md" not in baseline
    assert "c.md" not in baseline


def test_a_push_write_does_not_make_the_watcher_report_a_change(tmp_path: Path):
    vault = tmp_path / "vault"
    perm = vault / "30_Permanent"
    perm.mkdir(parents=True)
    note = perm / "ZTL - 01AAA - propria.md"
    note.write_text("a\n", encoding="utf-8", newline="\n")
    now = [0.0]
    watcher = VaultWatcher(clock=lambda: now[0])
    watcher.reset(vault)
    note.write_text("a!\n", encoding="utf-8", newline="\n")
    watcher.note_own_writes(vault, {"30_Permanent/ZTL - 01AAA - propria.md"})
    now[0] = 10.0
    assert not watcher.check(vault, interval=10.0, debounce=0.0)
    other = perm / "ZTL - 01BBB - alheia.md"
    other.write_text("b\n", encoding="utf-8", newline="\n")
    now[0] = 20.0
    assert watcher.check(vault, interval=10.0, debounce=0.0)


def test_watcher_ignores_sync_write_and_still_sees_an_external_edit(tmp_path: Path):
    vault = tmp_path / "vault"
    perm = vault / "30_Permanent"
    perm.mkdir(parents=True)
    own = perm / "ZTL - 01AAA - propria.md"
    other = perm / "ZTL - 01BBB - alheia.md"
    own.write_text("a\n", encoding="utf-8", newline="\n")
    other.write_text("b\n", encoding="utf-8", newline="\n")
    now = [0.0]
    watcher = VaultWatcher(clock=lambda: now[0])
    watcher.reset(vault)
    before = snapshot_vault(vault)
    own.write_text("a!\n", encoding="utf-8", newline="\n")
    other.write_text("b!\n", encoding="utf-8", newline="\n")
    after = snapshot_vault(vault)
    watcher.reset(
        vault,
        baseline=absorb_sync_writes(before, after, {"30_Permanent/ZTL - 01AAA - propria.md"}),
    )
    now[0] = 10.0
    assert not watcher.check(vault, interval=10.0, debounce=15.0)
    now[0] = 30.0
    assert watcher.check(vault, interval=10.0, debounce=15.0)

    watcher.reset(vault)
    own.write_text("a!!\n", encoding="utf-8", newline="\n")
    after_own = snapshot_vault(vault)
    before_own = {key: value for key, value in after_own.items() if not key.endswith("propria.md")}
    before_own["30_Permanent/ZTL - 01AAA - propria.md"] = before[
        "30_Permanent/ZTL - 01AAA - propria.md"
    ]
    watcher.reset(
        vault,
        baseline=absorb_sync_writes(
            before_own, after_own, {"30_Permanent/ZTL - 01AAA - propria.md"}
        ),
    )
    now[0] = 40.0
    assert not watcher.check(vault, interval=10.0, debounce=0.0)


def test_web_worker_auto_syncs_new_manual_note_once(tmp_path: Path, monkeypatch):
    for var in ("GOOGLE_API_KEY", "GEMINI_API_KEY", "OPENAI_API_KEY"):
        monkeypatch.delenv(var, raising=False)

    vault = tmp_path / "vault"
    (vault / "30_Permanent").mkdir(parents=True)
    config = tmp_path / "config.yaml"
    config.write_text(
        "\n".join(
            [
                f"vault_path: {vault}",
                f"inbox_path: {tmp_path / 'inbox'}",
                f"chroma_path: {tmp_path / 'chroma'}",
                f"state_db_path: {tmp_path / 'state.db'}",
                f"cache_path: {tmp_path / 'cache'}",
                "embedding:",
                "  provider: openai",
                "web:",
                "  auto_sync_interval_seconds: 0.05",
                "  auto_sync_debounce_seconds: 0.05",
            ]
        ),
        encoding="utf-8",
    )

    worker = WebWorker(ConfigCache(config))
    worker.start()
    try:
        note = vault / "30_Permanent" / "ZTL - 01ARZ3NDEKTSV4RRFFQ69G5FB0 - nota-offline.md"
        _write_md(
            note,
            {
                "type": "permanent",
                "note_id": "01ARZ3NDEKTSV4RRFFQ69G5FB0",
                "origin": "manual",
                "title": "Offline",
            },
            "> **Tese**: Nota escrita fora.",
        )

        deadline = time.monotonic() + 30.0
        auto_jobs = []
        while time.monotonic() < deadline:
            db = StateDB(tmp_path / "state.db")
            try:
                auto_jobs = [
                    j
                    for j in db.list_web_jobs()
                    if j["operation"] == "sync" and (j.get("payload") or {}).get("source") == "auto"
                ]
                if (
                    auto_jobs
                    and auto_jobs[0]["state"] == "succeeded"
                    and worker._watcher._baseline == snapshot_vault(vault)
                ):
                    break
            finally:
                db.close()
            time.sleep(0.05)

        assert len(auto_jobs) == 1
        assert auto_jobs[0]["state"] == "succeeded"

        db = StateDB(tmp_path / "state.db")
        try:
            notes = db.list_notes()
            assert len(notes) == 1
            assert notes[0]["title"] == "Offline"
        finally:
            db.close()
    finally:
        worker.stop()

    # After stopping the worker, baseline matches disk (no sync loop)
    assert worker._watcher._baseline == snapshot_vault(vault)


def test_web_worker_preserves_edits_arriving_during_sync(tmp_path: Path, monkeypatch):
    for var in ("GOOGLE_API_KEY", "GEMINI_API_KEY", "OPENAI_API_KEY"):
        monkeypatch.delenv(var, raising=False)

    vault = tmp_path / "vault"
    (vault / "30_Permanent").mkdir(parents=True)
    config = tmp_path / "config.yaml"
    config.write_text(
        "\n".join(
            [
                f"vault_path: {vault}",
                f"inbox_path: {tmp_path / 'inbox'}",
                f"chroma_path: {tmp_path / 'chroma'}",
                f"state_db_path: {tmp_path / 'state.db'}",
                f"cache_path: {tmp_path / 'cache'}",
                "embedding:",
                "  provider: openai",
                "web:",
                "  auto_sync_interval_seconds: 0.05",
                "  auto_sync_debounce_seconds: 0.05",
            ]
        ),
        encoding="utf-8",
    )

    real_dispatch = WebWorker._dispatch
    injected = False

    def dispatch_with_concurrent_edit(*args, **kwargs):
        nonlocal injected
        result = real_dispatch(*args, **kwargs)
        operation = args[3] if len(args) > 3 else kwargs.get("operation")
        if operation == "sync" and not injected:
            injected = True
            _write_md(
                vault / "30_Permanent" / "ZTL - 01ARZ3NDEKTSV4RRFFQ69G5FB1 - concorrente.md",
                {
                    "type": "permanent",
                    "note_id": "01ARZ3NDEKTSV4RRFFQ69G5FB1",
                    "origin": "manual",
                    "title": "Concorrente",
                },
                "> **Tese**: Chegou durante o sync.",
            )
        return result

    monkeypatch.setattr(WebWorker, "_dispatch", staticmethod(dispatch_with_concurrent_edit))

    worker = WebWorker(ConfigCache(config))
    worker.start()
    try:
        _write_md(
            vault / "30_Permanent" / "ZTL - nota-inicial.md",
            {"type": "permanent", "title": "Inicial"},
            "> **Tese**: Disparou o primeiro sync.",
        )

        deadline = time.monotonic() + 30.0
        auto_jobs = []
        titles: set[str] = set()
        while time.monotonic() < deadline:
            db = StateDB(tmp_path / "state.db")
            try:
                auto_jobs = [
                    j
                    for j in db.list_web_jobs()
                    if j["operation"] == "sync" and (j.get("payload") or {}).get("source") == "auto"
                ]
                titles = {n["title"] for n in db.list_notes()}
                all_done = auto_jobs and all(j["state"] == "succeeded" for j in auto_jobs)
                if (
                    injected
                    and len(auto_jobs) >= 2
                    and all_done
                    and {"Inicial", "Concorrente"} <= titles
                    and worker._watcher._baseline == snapshot_vault(vault)
                ):
                    break
            finally:
                db.close()
            time.sleep(0.05)

        assert injected
        assert len(auto_jobs) >= 2
        assert all(j["state"] == "succeeded" for j in auto_jobs)
        assert {"Inicial", "Concorrente"} <= titles
    finally:
        worker.stop()

    assert worker._watcher._baseline == snapshot_vault(vault)


def test_vault_watcher_does_not_busy_spin_when_debounce_elapsed_and_lock_busy(tmp_path: Path):
    vault = tmp_path / "vault"
    perm = vault / "30_Permanent"
    perm.mkdir(parents=True)
    now = [0.0]
    watcher = VaultWatcher(clock=lambda: now[0])
    watcher.reset(vault)

    (perm / "ZTL - 01ABC - nova.md").write_text("---\ntitle: X\n---\n\nCorpo", encoding="utf-8")
    now[0] = 10.0
    assert not watcher.check(vault, interval=10.0, debounce=15.0)

    # Debounce elapsed at t=25: check() returns True, then lock-busy defers to next_wait
    now[0] = 25.0
    assert watcher.check(vault, interval=10.0, debounce=15.0)
    assert watcher.next_wait(interval=10.0, debounce=15.0, default=30.0, retry_wait=2.0) == 2.0


def test_other_vault_readers_and_conflict_scan_handle_syncthing_artifacts(tmp_path: Path):
    vault = tmp_path / "vault"
    cfg = AppConfig(vault_path=vault, state_db_path=tmp_path / "state.db")
    for folder in (
        "00_Inbox",
        "10_Sources",
        "20_Literature",
        "30_Permanent",
        "40_MOCs",
        ".stversions",
        ".obsidian/cache",
    ):
        (vault / folder).mkdir(parents=True, exist_ok=True)

    conflict = ".sync-conflict-20261202-170000-ABCDEFG"
    src_real = vault / "10_Sources" / "SRC - Silva2024 - obra.md"
    src_conflict = vault / "10_Sources" / f"SRC - Silva2024 - obra{conflict}.md"
    _write_md(
        src_conflict,
        {
            "type": "source",
            "source_id": "@Silva2024",
            "citekey": "Silva2024",
            "title": "Conflito",
            "isbn": "9788533302273",
            "checksum": "abc",
        },
        "# Conflito",
    )
    _write_md(
        src_real,
        {
            "type": "source",
            "source_id": "@Silva2024",
            "citekey": "Silva2024",
            "title": "Obra Real",
            "isbn": "9788533302273",
            "checksum": "abc",
        },
        "# Obra Real",
    )

    # Library sources & new_note resolvers pick only the real SRC
    assert source_note_path(cfg, "@Silva2024") == src_real
    assert source_note_paths(cfg) == {"@Silva2024": src_real}
    surviving = find_surviving_source(vault, checksum="abc")
    assert surviving is not None and surviving["path"] == src_real
    resolved_path, _ = resolve_src_in_vault(cfg, "@Silva2024")
    assert resolved_path == src_real

    # next_manual_chunk_index ignores conflict LIT files with higher chunk_index
    lit_dir = vault / "20_Literature" / "Silva2024"
    lit_real = lit_dir / "LIT - Silva2024 - p001 - real-0001.md"
    _write_md(lit_real, {"chunk_index": 1}, "x")
    _write_md(lit_dir / f"LIT - Silva2024 - p002 - conf-0009{conflict}.md", {"chunk_index": 9}, "x")
    assert next_manual_chunk_index(vault, "@Silva2024") == 2

    # orphan_moc_files ignores conflict MOCs even with origin: pipeline
    moc_conflict = vault / "40_MOCs" / f"MOC - 01ABC - tema{conflict}.md"
    _write_md(moc_conflict, {"type": "moc", "moc_id": "01ABC", "origin": "pipeline"}, "x")

    # clean_wikilinks_in_vault does not rewrite conflict copies
    ztl_conflict = vault / "30_Permanent" / f"ZTL - 01ABC - nota{conflict}.md"
    _write_md(
        ztl_conflict,
        {"type": "permanent", "note_id": "01ABC", "origin": "pipeline"},
        "[[SRC - Silva2024 - obra]]",
    )
    original_conflict_text = ztl_conflict.read_text(encoding="utf-8")

    # Malformed block in .stversions or conflict file must NOT trigger doctor false positives
    (vault / ".stversions" / "broken.md").write_text(
        "<!-- zettel:auto-backlinks:start -->", encoding="utf-8"
    )
    (vault / "30_Permanent" / f"ZTL - 01ABD - broken{conflict}.md").write_text(
        "<!-- zettel:auto-backlinks:start -->", encoding="utf-8"
    )
    assert vault_notes_with_malformed_blocks(vault) == []

    # partition_vault_notes keeps conflict copies safe during init --reset
    pipeline_paths, kept_paths = partition_vault_notes(vault)
    assert moc_conflict in kept_paths
    assert ztl_conflict in kept_paths
    assert moc_conflict not in pipeline_paths

    # Conflict in 00_Inbox is reported; .stversions and .obsidian/cache are ignored
    inbox_conflict = vault / "00_Inbox" / f"rascunho{conflict}.md"
    inbox_conflict.write_text("rascunho", encoding="utf-8")
    (vault / ".stversions" / f"antigo{conflict}.md").write_text("old", encoding="utf-8")
    (vault / ".obsidian" / "cache" / f"tmp{conflict}.md").write_text("cache", encoding="utf-8")

    conflicts = find_sync_conflicts(vault)
    assert src_conflict in conflicts
    assert moc_conflict in conflicts
    assert ztl_conflict in conflicts
    assert inbox_conflict in conflicts
    assert all(".stversions" not in p.parts and "cache" not in p.parts for p in conflicts)

    db = StateDB(cfg.state_db_path)
    try:
        assert orphan_moc_files(cfg, db) == []
        updated = clean_wikilinks_in_vault(
            cfg, db, {"SRC - Silva2024 - obra"}, exclude_paths={src_real, lit_real}
        )
        assert updated == 0
        assert ztl_conflict.read_text(encoding="utf-8") == original_conflict_text
    finally:
        db.close()


def test_web_worker_defers_auto_sync_while_oplock_is_held(tmp_path: Path):
    vault = tmp_path / "vault"
    (vault / "30_Permanent").mkdir(parents=True)
    config = tmp_path / "config.yaml"
    config.write_text(
        "\n".join(
            [
                f"vault_path: {vault}",
                f"inbox_path: {tmp_path / 'inbox'}",
                f"chroma_path: {tmp_path / 'chroma'}",
                f"state_db_path: {tmp_path / 'state.db'}",
                f"cache_path: {tmp_path / 'cache'}",
                "web:",
                "  auto_sync_interval_seconds: 10",
                "  auto_sync_debounce_seconds: 15",
            ]
        ),
        encoding="utf-8",
    )

    now = [0.0]
    worker = WebWorker(ConfigCache(config), clock=lambda: now[0])
    cfg = worker.config.get()
    worker._watcher.reset(vault)

    _write_md(
        vault / "30_Permanent" / "ZTL - bloqueada.md",
        {"type": "permanent", "title": "Bloqueada"},
        "> **Tese**: Esperando trava.",
    )

    lock = OperationLock(lock_path(cfg))
    lock.acquire("connect", "cli")
    try:
        now[0] = 10.0
        assert not worker._maybe_enqueue_auto_sync()
        now[0] = 25.0
        assert not worker._maybe_enqueue_auto_sync()
        db = StateDB(cfg.state_db_path)
        try:
            assert db.list_web_jobs() == []
        finally:
            db.close()
    finally:
        lock.release()

    now[0] = 35.0
    assert worker._maybe_enqueue_auto_sync()
    db = StateDB(cfg.state_db_path)
    try:
        jobs = db.list_web_jobs()
        assert len(jobs) == 1
        assert jobs[0]["operation"] == "sync"
        assert jobs[0]["payload"] == {"source": "auto"}
    finally:
        db.close()


def test_auto_sync_config_defaults_and_operational_yaml():
    defaults = WebConfig()
    assert defaults.auto_sync_interval_seconds == 0.0
    assert defaults.auto_sync_debounce_seconds == 15.0

    operational = load_config()
    assert operational.web.auto_sync_interval_seconds == 10.0
    assert operational.web.auto_sync_debounce_seconds == 15.0
