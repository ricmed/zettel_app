"""Add one GitHub issue to the Zettel Project (Tarefas - Agent Skills).

Uses Python's stdlib HTTP client so system/sandbox proxy and CA env vars
(``https_proxy``, ``SSL_CERT_FILE``, ``REQUESTS_CA_BUNDLE``) are honored on
Windows as well as Linux/macOS. Auth token is read from ``GH_TOKEN``,
``GITHUB_TOKEN``, or locally via ``gh auth token``.

Examples:
  python tools/gh_project_task.py add --title "Corrigir paging MD" --priority p4 --area harvest
  python tools/gh_project_task.py add --title "..." --body-file body.md --parent 10
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import ssl
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

GITHUB_API_BASE = "https://api.github.com"

DEFAULT_REPO = os.environ.get("ZETTEL_GH_REPO", "ricmed/zettel_app")
DEFAULT_OWNER = os.environ.get("ZETTEL_GH_OWNER", "ricmed")
DEFAULT_PROJECT_NUMBER = int(os.environ.get("ZETTEL_GH_PROJECT", "3"))
DEFAULT_MILESTONE = os.environ.get("ZETTEL_GH_MILESTONE", "Agent Skills & progressive disclosure")
DEFAULT_PARENT = os.environ.get("ZETTEL_GH_PARENT", "10")
DEFAULT_STATUS = "Todo"

PRIORITY_LABELS = {f"p{i}": f"priority:p{i}" for i in range(6)}
AREA_LABELS = {
    "cli": "area:cli",
    "extract": "area:extract",
    "harvest": "area:harvest",
    "ask": "area:ask",
    "evals": "area:evals",
    "web": "area:web",
}


class GitHubTaskError(RuntimeError):
    """Error raised when a GitHub API or local credential operation fails."""


class GitHubAPIError(GitHubTaskError):
    """HTTP error returned by the GitHub REST or GraphQL API."""

    def __init__(self, status: int, message: str, body: str = "") -> None:
        super().__init__(message)
        self.status = status
        self.body = body


def _ssl_context() -> ssl.SSLContext:
    """Build an SSLContext honoring custom CA bundle env vars if set."""
    cafile = (
        os.environ.get("SSL_CERT_FILE")
        or os.environ.get("REQUESTS_CA_BUNDLE")
        or os.environ.get("CURL_CA_BUNDLE")
    )
    if cafile:
        return ssl.create_default_context(cafile=cafile)
    return ssl.create_default_context()


def get_github_token() -> str:
    """Return a GitHub token from env vars or local ``gh auth token``."""
    token = (os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN") or "").strip()
    if token:
        return token

    gh_bin = shutil.which("gh")
    if gh_bin:
        proc = subprocess.run(  # noqa: S603
            [gh_bin, "auth", "token"],
            check=False,
            text=True,
            encoding="utf-8",
            capture_output=True,
        )
        token = (proc.stdout or "").strip()
        if proc.returncode == 0 and token:
            return token

    raise GitHubTaskError(
        "GitHub token not found. Set GH_TOKEN / GITHUB_TOKEN or run `gh auth login`."
    )


def _http_json(
    method: str,
    url: str,
    *,
    payload: dict | None = None,
    token: str | None = None,
) -> dict | list:
    if not url.startswith("https://"):
        raise GitHubTaskError(f"Unsupported URL scheme: {url}")

    resolved_token = token or get_github_token()
    headers = {
        "Authorization": f"Bearer {resolved_token}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "zettel-gh-project-task",
    }
    data: bytes | None = None
    if payload is not None:
        headers["Content-Type"] = "application/json; charset=utf-8"
        data = json.dumps(payload).encode("utf-8")

    req = urllib.request.Request(url, data=data, headers=headers, method=method)  # noqa: S310
    try:
        with urllib.request.urlopen(req, context=_ssl_context(), timeout=30) as resp:  # noqa: S310
            raw = resp.read().decode("utf-8")
    except urllib.error.HTTPError as exc:
        err_body = exc.read().decode("utf-8", errors="replace") if exc.fp else ""
        raise GitHubAPIError(
            exc.code,
            f"GitHub API {method} {url} -> {exc.code}: {err_body}",
            err_body,
        ) from exc

    return json.loads(raw) if raw else {}


def rest(
    method: str,
    path: str,
    *,
    payload: dict | None = None,
    params: dict[str, str] | None = None,
) -> dict | list:
    """Execute a GitHub REST API request and parse its JSON response."""
    url = f"{GITHUB_API_BASE}/{path.lstrip('/')}"
    if params:
        url = f"{url}?{urllib.parse.urlencode(params)}"
    return _http_json(method, url, payload=payload)


def graphql(query: str, variables: dict) -> dict:
    """Execute a GitHub GraphQL query or mutation and return ``data``."""
    data = _http_json(
        "POST",
        f"{GITHUB_API_BASE}/graphql",
        payload={"query": query, "variables": variables},
    )
    if not isinstance(data, dict):
        raise GitHubTaskError(f"Unexpected GraphQL response: {data!r}")
    if data.get("errors"):
        raise GitHubTaskError(json.dumps(data["errors"], indent=2))
    return data["data"]


def _format_issue(data: dict) -> dict:
    return {
        "number": data["number"],
        "url": data["html_url"],
        "title": data["title"],
        "databaseId": data["id"],
        "nodeId": data["node_id"],
    }


def issue_payload(repo: str, number: int) -> dict:
    """Fetch a single issue payload by repository and number."""
    data = rest("GET", f"/repos/{repo}/issues/{number}")
    if not isinstance(data, dict):
        raise GitHubTaskError(f"Unexpected issue payload for #{number}: {data!r}")
    return _format_issue(data)


def find_issue_by_title(repo: str, title: str) -> dict | None:
    """Find an open issue (excluding pull requests) by exact title match."""
    items = rest(
        "GET",
        f"/repos/{repo}/issues",
        params={"state": "open", "per_page": "100"},
    )
    if not isinstance(items, list):
        raise GitHubTaskError(f"Unexpected issue listing response: {items!r}")
    for item in items:
        if "pull_request" in item:
            continue
        if item.get("title") == title:
            return _format_issue(item)
    return None


def resolve_milestone_number(repo: str, milestone: str) -> int:
    """Resolve a milestone title or numeric string to its GitHub milestone number."""
    if milestone.isdigit():
        return int(milestone)
    for state in ("open", "all"):
        items = rest(
            "GET",
            f"/repos/{repo}/milestones",
            params={"state": state, "per_page": "100"},
        )
        if isinstance(items, list):
            for item in items:
                if item.get("title") == milestone:
                    return int(item["number"])
    raise GitHubTaskError(f"Milestone not found in {repo}: {milestone}")


def create_issue(
    repo: str,
    title: str,
    body: str,
    labels: list[str],
    milestone: str | None,
) -> dict:
    """Create a GitHub issue, or return an existing open one with the same title."""
    existing = find_issue_by_title(repo, title)
    if existing:
        print(f"issue exists: {existing['url']}", file=sys.stderr)
        return existing

    payload: dict[str, object] = {"title": title, "body": body}
    if labels:
        payload["labels"] = labels
    if milestone:
        payload["milestone"] = resolve_milestone_number(repo, milestone)

    created = rest("POST", f"/repos/{repo}/issues", payload=payload)
    if not isinstance(created, dict):
        raise GitHubTaskError(f"Unexpected create-issue response: {created!r}")
    issue = _format_issue(created)
    print(f"issue created: {issue['url']}", file=sys.stderr)
    return issue


def link_sub_issue(repo: str, parent: int, child_database_id: int) -> None:
    """Attach a child issue to its parent issue, ignoring duplicate-link errors."""
    try:
        rest(
            "POST",
            f"/repos/{repo}/issues/{parent}/sub_issues",
            payload={"sub_issue_id": child_database_id},
        )
    except GitHubAPIError as exc:
        msg = f"{exc} {exc.body}".lower()
        if "already" in msg or "duplicate" in msg:
            print(f"sub-issue already linked to #{parent}", file=sys.stderr)
            return
        raise
    print(f"sub-issue linked -> #{parent}", file=sys.stderr)


def _query_project_v2(owner: str, project_number: int) -> dict:
    fields_fragment = """
      id
      fields(first: 50) {
        nodes {
          ... on ProjectV2SingleSelectField {
            id
            name
            options { id name }
          }
        }
      }
    """
    for root_field in ("user", "organization"):
        query = f"""
        query($owner: String!, $number: Int!) {{
          {root_field}(login: $owner) {{
            projectV2(number: $number) {{
              {fields_fragment}
            }}
          }}
        }}
        """
        try:
            data = graphql(query, {"owner": owner, "number": project_number})
        except GitHubTaskError:
            if root_field == "organization":
                raise
            continue
        owner_obj = data.get(root_field) or {}
        project = owner_obj.get("projectV2")
        if project:
            return project
    raise GitHubTaskError(f"Project #{project_number} not found for owner '{owner}'.")


def project_status_info(owner: str, project_number: int, status_name: str) -> tuple[str, str, str]:
    """Return ``(project_id, status_field_id, status_option_id)`` for a Project v2."""
    project = _query_project_v2(owner, project_number)
    nodes = (project.get("fields") or {}).get("nodes") or []
    status_field_obj = next((f for f in nodes if f and f.get("name") == "Status"), None)
    if not status_field_obj:
        raise GitHubTaskError(f"Status field not found in project #{project_number}.")
    option = next(
        (o for o in status_field_obj.get("options", []) if o.get("name") == status_name),
        None,
    )
    if not option:
        raise GitHubTaskError(
            f"Status option '{status_name}' not found in project #{project_number}."
        )
    return project["id"], status_field_obj["id"], option["id"]


def issue_already_in_project(repo: str, issue_number: int, project_number: int) -> bool:
    """Check whether ``issue_number`` is already linked to ``project_number``."""
    repo_owner, _, repo_name = repo.partition("/")
    query = """
    query($repoOwner: String!, $repoName: String!, $issueNumber: Int!) {
      repository(owner: $repoOwner, name: $repoName) {
        issue(number: $issueNumber) {
          projectItems(first: 20) {
            nodes {
              project { number }
            }
          }
        }
      }
    }
    """
    data = graphql(
        query,
        {
            "repoOwner": repo_owner,
            "repoName": repo_name,
            "issueNumber": issue_number,
        },
    )
    issue_obj = (data.get("repository") or {}).get("issue") or {}
    nodes = (issue_obj.get("projectItems") or {}).get("nodes") or []
    return any((node.get("project") or {}).get("number") == project_number for node in nodes)


def add_to_project(project_id: str, content_id: str) -> str:
    """Add an issue node to a Project v2 board and return the created item ID."""
    query = """
    mutation($projectId: ID!, $contentId: ID!) {
      addProjectV2ItemById(input: {
        projectId: $projectId
        contentId: $contentId
      }) {
        item { id }
      }
    }
    """
    data = graphql(query, {"projectId": project_id, "contentId": content_id})
    item_id = ((data.get("addProjectV2ItemById") or {}).get("item") or {}).get("id")
    if not item_id:
        raise GitHubTaskError(f"addProjectV2ItemById returned no id: {data}")
    print(f"project item: {item_id}", file=sys.stderr)
    return item_id


def set_status(project_id: str, item_id: str, field_id: str, option_id: str) -> None:
    """Update a Project v2 item's single-select Status field."""
    query = """
    mutation($projectId: ID!, $itemId: ID!, $fieldId: ID!, $optionId: String!) {
      updateProjectV2ItemFieldValue(input: {
        projectId: $projectId
        itemId: $itemId
        fieldId: $fieldId
        value: { singleSelectOptionId: $optionId }
      }) { projectV2Item { id } }
    }
    """
    graphql(
        query,
        {
            "projectId": project_id,
            "itemId": item_id,
            "fieldId": field_id,
            "optionId": option_id,
        },
    )


def collect_labels(args: argparse.Namespace) -> list[str]:
    """Deduplicate priority, area, extra, and type labels preserving order."""
    labels: list[str] = []
    if args.priority:
        labels.append(PRIORITY_LABELS[args.priority])
    if args.area:
        labels.append(AREA_LABELS[args.area])
    labels.extend(args.label or [])
    if args.type_label:
        labels.append(args.type_label)
    seen: set[str] = set()
    out: list[str] = []
    for lab in labels:
        if lab not in seen:
            seen.add(lab)
            out.append(lab)
    return out


def read_body(args: argparse.Namespace) -> str:
    """Read the issue markdown body from file, argument, or stdin."""
    if args.body_file:
        return Path(args.body_file).read_text(encoding="utf-8")
    if args.body:
        return args.body
    if not sys.stdin.isatty():
        return sys.stdin.read()
    return args.title


def cmd_add(args: argparse.Namespace) -> int:
    """Create or reuse an issue, link optional parent, and pin it to the Project."""
    body = read_body(args).strip() or args.title
    labels = collect_labels(args)
    milestone = None if args.no_milestone else args.milestone
    issue = create_issue(args.repo, args.title, body, labels, milestone)

    parent = None if args.no_parent else args.parent
    if parent:
        link_sub_issue(args.repo, int(parent), int(issue["databaseId"]))

    if not issue_already_in_project(args.repo, issue["number"], args.project):
        project_id, field_id, option_id = project_status_info(args.owner, args.project, args.status)
        item_id = add_to_project(project_id, issue["nodeId"])
        set_status(project_id, item_id, field_id, option_id)
        print(f"status {args.status}: #{issue['number']}", file=sys.stderr)
    else:
        print(f"already in project: #{issue['number']}", file=sys.stderr)

    result = {
        "number": issue["number"],
        "url": issue["url"],
        "title": issue["title"],
        "project": f"https://github.com/users/{args.owner}/projects/{args.project}",
        "parent": int(parent) if parent else None,
        "labels": labels,
    }
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


def build_parser() -> argparse.ArgumentParser:
    """Build the CLI argument parser."""
    parser = argparse.ArgumentParser(
        description="Create a GitHub issue and add it to the Zettel Project board.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    add = sub.add_parser("add", help="Create issue (idempotent by title) and pin to the Project")
    add.add_argument("--title", required=True, help="Issue title (imperative PT-BR)")
    add.add_argument("--body", default="", help="Markdown body (or pipe stdin / --body-file)")
    add.add_argument("--body-file", help="Path to markdown body")
    add.add_argument(
        "--priority",
        choices=sorted(PRIORITY_LABELS),
        help="Adds label priority:pN",
    )
    add.add_argument(
        "--area",
        choices=sorted(AREA_LABELS),
        help="Adds label area:<name>",
    )
    add.add_argument(
        "--label",
        action="append",
        default=[],
        help="Extra label (repeatable)",
    )
    add.add_argument(
        "--type-label",
        default="enhancement",
        help="Type label (default: enhancement). Use '' to skip.",
    )
    add.add_argument("--repo", default=DEFAULT_REPO)
    add.add_argument("--owner", default=DEFAULT_OWNER)
    add.add_argument("--project", type=int, default=DEFAULT_PROJECT_NUMBER)
    add.add_argument("--milestone", default=DEFAULT_MILESTONE)
    add.add_argument("--no-milestone", action="store_true")
    add.add_argument(
        "--parent",
        default=DEFAULT_PARENT,
        help="Parent epic issue number (default: 10). Empty / --no-parent to skip.",
    )
    add.add_argument("--no-parent", action="store_true")
    add.add_argument("--status", default=DEFAULT_STATUS, help="Project Status option")
    add.set_defaults(func=cmd_add)
    return parser


def main(argv: list[str] | None = None) -> int:
    """CLI entrypoint."""
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.type_label == "":
        args.type_label = None
    if args.parent == "":
        args.no_parent = True
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
