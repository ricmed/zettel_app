"""Static checks for the local dual-stack Compose override (#535)."""

from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OVERRIDE = ROOT / "docker-compose.hub-local.yml"


def test_hub_local_override_isolates_project_and_paths():
    text = OVERRIDE.read_text(encoding="utf-8")
    assert "name: zettel-hub-local" in text
    assert "image: zettel-app-hub-local" in text
    assert "ZETTEL_SYNC_ROLE: hub" in text
    assert "./.local-instances/hub/data:/app/data" in text
    assert "./.local-instances/hub/vault:/app/vault" in text
    assert "./config:/app/config:ro" in text
    assert 'ports: !override' in text
    assert "127.0.0.1:5000:5000" in text
    assert "env_file: !override" in text
    assert ".env.hub" in text


def test_gitignore_covers_dual_stack_artifacts():
    text = (ROOT / ".gitignore").read_text(encoding="utf-8")
    assert ".env.hub" in text
    assert ".local-instances/" in text
