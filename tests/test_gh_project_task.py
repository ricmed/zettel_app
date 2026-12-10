"""Hermetic unit tests for tools/gh_project_task.py."""

from __future__ import annotations

import importlib.util
import json
import ssl
from pathlib import Path
from types import SimpleNamespace

import pytest

_SCRIPT_PATH = Path(__file__).resolve().parents[1] / "tools" / "gh_project_task.py"
_SPEC = importlib.util.spec_from_file_location("gh_project_task", _SCRIPT_PATH)
assert _SPEC is not None and _SPEC.loader is not None
gh_task = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(gh_task)


def test_ssl_context_prefers_ca_bundle_env_vars(monkeypatch):
    calls: list[str | None] = []

    def fake_ctx(*, cafile: str | None = None):
        calls.append(cafile)
        return "ctx"

    monkeypatch.setattr(ssl, "create_default_context", fake_ctx)
    monkeypatch.setenv("SSL_CERT_FILE", "/tmp/proxy-ca.pem")
    monkeypatch.delenv("REQUESTS_CA_BUNDLE", raising=False)
    monkeypatch.delenv("CURL_CA_BUNDLE", raising=False)

    assert gh_task._ssl_context() == "ctx"
    assert calls == ["/tmp/proxy-ca.pem"]

    monkeypatch.delenv("SSL_CERT_FILE")
    monkeypatch.setenv("REQUESTS_CA_BUNDLE", "/tmp/req-ca.pem")
    assert gh_task._ssl_context() == "ctx"
    assert calls[-1] == "/tmp/req-ca.pem"

    monkeypatch.delenv("REQUESTS_CA_BUNDLE")
    assert gh_task._ssl_context() == "ctx"
    assert calls[-1] is None


def test_get_github_token_env_and_gh_fallback(monkeypatch):
    monkeypatch.setenv("GH_TOKEN", "env-token")
    assert gh_task.get_github_token() == "env-token"

    monkeypatch.delenv("GH_TOKEN")
    monkeypatch.setenv("GITHUB_TOKEN", "gh-action-token")
    assert gh_task.get_github_token() == "gh-action-token"

    monkeypatch.delenv("GITHUB_TOKEN")
    monkeypatch.setattr(gh_task.shutil, "which", lambda _name: "gh")
    monkeypatch.setattr(
        gh_task.subprocess,
        "run",
        lambda *_a, **_kw: SimpleNamespace(returncode=0, stdout="cli-token\n"),
    )
    assert gh_task.get_github_token() == "cli-token"

    monkeypatch.setattr(
        gh_task.subprocess,
        "run",
        lambda *_a, **_kw: SimpleNamespace(returncode=1, stdout=""),
    )
    with pytest.raises(gh_task.GitHubTaskError, match="GitHub token not found"):
        gh_task.get_github_token()


def test_find_issue_by_title_ignores_pull_requests(monkeypatch):
    sample = [
        {
            "number": 100,
            "title": "Alvo",
            "html_url": "https://github.com/o/r/pull/100",
            "id": 1000,
            "node_id": "PR_1",
            "pull_request": {"url": "..."},
        },
        {
            "number": 101,
            "title": "Alvo",
            "html_url": "https://github.com/o/r/issues/101",
            "id": 1010,
            "node_id": "I_1",
        },
    ]
    monkeypatch.setattr(gh_task, "rest", lambda *_a, **_kw: sample)

    found = gh_task.find_issue_by_title("o/r", "Alvo")
    assert found == {
        "number": 101,
        "url": "https://github.com/o/r/issues/101",
        "title": "Alvo",
        "databaseId": 1010,
        "nodeId": "I_1",
    }
    assert gh_task.find_issue_by_title("o/r", "Inexistente") is None


def test_create_issue_idempotent_and_milestone_resolution(monkeypatch):
    calls: list[tuple[str, str, dict | None]] = []

    def fake_rest(method: str, path: str, *, payload=None, params=None):
        calls.append((method, path, payload))
        if method == "GET" and path.endswith("/issues"):
            return [
                {
                    "number": 55,
                    "title": "Existente",
                    "html_url": "https://github.com/o/r/issues/55",
                    "id": 550,
                    "node_id": "I_55",
                }
            ]
        if method == "GET" and path.endswith("/milestones"):
            return [{"number": 7, "title": "Milestone X"}]
        if method == "POST" and path.endswith("/issues"):
            return {
                "number": 56,
                "title": payload["title"],
                "html_url": "https://github.com/o/r/issues/56",
                "id": 560,
                "node_id": "I_56",
            }
        raise AssertionError(f"Unexpected REST call: {method} {path}")

    monkeypatch.setattr(gh_task, "rest", fake_rest)

    reused = gh_task.create_issue("o/r", "Existente", "body", ["enhancement"], "Milestone X")
    assert reused["number"] == 55
    assert not any(m == "POST" for m, _p, _pl in calls)

    created = gh_task.create_issue("o/r", "Nova", "corpo", ["priority:p3"], "Milestone X")
    assert created["number"] == 56
    post_payload = next(pl for m, _p, pl in calls if m == "POST")
    assert post_payload == {
        "title": "Nova",
        "body": "corpo",
        "labels": ["priority:p3"],
        "milestone": 7,
    }


def test_link_sub_issue_tolerates_duplicate_and_reraises_other(monkeypatch):
    def dup_rest(*_a, **_kw):
        raise gh_task.GitHubAPIError(422, "already linked", '{"message":"already exists"}')

    monkeypatch.setattr(gh_task, "rest", dup_rest)
    gh_task.link_sub_issue("o/r", 10, 999)

    def fail_rest(*_a, **_kw):
        raise gh_task.GitHubAPIError(403, "forbidden", "missing scope")

    monkeypatch.setattr(gh_task, "rest", fail_rest)
    with pytest.raises(gh_task.GitHubAPIError):
        gh_task.link_sub_issue("o/r", 10, 999)


def test_cmd_add_creates_links_and_sets_status_only_when_not_in_project(
    monkeypatch, capsys, tmp_path
):
    body_file = tmp_path / "body.md"
    body_file.write_text("## Resumo\nTeste\n", encoding="utf-8")

    graphql_calls: list[tuple[str, dict]] = []
    rest_calls: list[tuple[str, str, dict | None]] = []
    in_project = False

    def fake_rest(method: str, path: str, *, payload=None, params=None):
        rest_calls.append((method, path, payload))
        if method == "GET" and path.endswith("/issues"):
            return []
        if method == "POST" and path.endswith("/issues"):
            return {
                "number": 700,
                "title": payload["title"],
                "html_url": "https://github.com/ricmed/zettel_app/issues/700",
                "id": 7000,
                "node_id": "I_700",
            }
        if method == "POST" and path.endswith("/sub_issues"):
            return {"id": 7000}
        raise AssertionError(f"Unexpected REST call: {method} {path}")

    def fake_graphql(query: str, variables: dict) -> dict:
        graphql_calls.append((query, variables))
        if "projectItems" in query:
            nodes = [{"project": {"number": 3}}] if in_project else []
            return {"repository": {"issue": {"projectItems": {"nodes": nodes}}}}
        if "projectV2(number:" in query:
            return {
                "user": {
                    "projectV2": {
                        "id": "PVT_3",
                        "fields": {
                            "nodes": [
                                {
                                    "id": "FLD_STATUS",
                                    "name": "Status",
                                    "options": [{"id": "OPT_TODO", "name": "Todo"}],
                                }
                            ]
                        },
                    }
                }
            }
        if "addProjectV2ItemById" in query:
            return {"addProjectV2ItemById": {"item": {"id": "PVTI_1"}}}
        if "updateProjectV2ItemFieldValue" in query:
            return {"updateProjectV2ItemFieldValue": {"projectV2Item": {"id": "PVTI_1"}}}
        raise AssertionError(f"Unexpected GraphQL query: {query}")

    monkeypatch.setattr(gh_task, "rest", fake_rest)
    monkeypatch.setattr(gh_task, "graphql", fake_graphql)

    rc = gh_task.main(
        [
            "add",
            "--title",
            "Criar cliente HTTP",
            "--body-file",
            str(body_file),
            "--priority",
            "p3",
            "--area",
            "cli",
            "--parent",
            "10",
            "--no-milestone",
        ]
    )
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    assert out == {
        "number": 700,
        "url": "https://github.com/ricmed/zettel_app/issues/700",
        "title": "Criar cliente HTTP",
        "project": "https://github.com/users/ricmed/projects/3",
        "parent": 10,
        "labels": ["priority:p3", "area:cli", "enhancement"],
    }
    assert any("addProjectV2ItemById" in q for q, _ in graphql_calls)
    assert any("updateProjectV2ItemFieldValue" in q for q, _ in graphql_calls)

    graphql_calls.clear()
    in_project = True
    rc2 = gh_task.main(
        [
            "add",
            "--title",
            "Criar cliente HTTP",
            "--body-file",
            str(body_file),
            "--no-parent",
            "--no-milestone",
        ]
    )
    assert rc2 == 0
    capsys.readouterr()
    assert not any("addProjectV2ItemById" in q for q, _ in graphql_calls)
    assert not any("updateProjectV2ItemFieldValue" in q for q, _ in graphql_calls)


def test_collect_labels_deduplicates_preserving_order():
    args = SimpleNamespace(
        priority="p2",
        area="web",
        label=["area:web", "custom"],
        type_label="enhancement",
    )
    assert gh_task.collect_labels(args) == [
        "priority:p2",
        "area:web",
        "custom",
        "enhancement",
    ]
