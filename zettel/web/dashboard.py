"""Dashboard."""

from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse

from zettel.web.rendering import render, service
from zettel.web.security import authenticated, redirect_login

router = APIRouter()

_BANDS = (
    ("baixissima", "Confiança baixíssima"),
    ("media", "Confiança média"),
    ("alta", "Confiança alta"),
)


def _extract_rejected_count(db) -> int:
    from zettel.review import is_extract_rejected

    return sum(1 for chunk in db.list_chunk_queue("rejected", None) if is_extract_rejected(chunk))


def attention_rows(dashboard: dict, extract_rejected: int) -> list[dict]:
    """Quality, confidence and the operational gaps the overview used to hide."""
    counts = dashboard["counts"]
    rows = [
        {"label": "Fontes incompletas", "value": counts.get("incomplete_sources", 0)},
        {"label": "Notas isoladas", "value": counts.get("isolated_notes", 0)},
        {
            "label": "Notas manuais",
            "value": counts.get("manual_notes", 0),
            "href": "/notes?origin=manual",
        },
    ]
    bands = {row["band"]: row["c"] for row in dashboard.get("confidence") or []}
    rows.extend(
        {"label": label, "value": bands[key], "href": "/review"}
        for key, label in _BANDS
        if key in bands
    )
    rows.extend(
        (
            {
                "label": "Chunks com falha",
                "value": counts.get("chunks_failed", 0),
                "href": "/pipeline",
            },
            {
                "label": "Assets com falha",
                "value": counts.get("assets_failed", 0),
                "href": "/pipeline",
            },
            {
                "label": "Arestas propostas",
                "value": counts.get("links_proposed", 0),
                "href": "/review?queue=links",
            },
            {
                "label": "Notas desde o último garden",
                "value": counts.get("notes_since_garden", 0),
                "href": "/pipeline",
            },
            {
                "label": "Rejeitados pelo extract",
                "value": extract_rejected,
                "href": "/review?queue=rejected",
            },
        )
    )
    return rows


@router.get("/", response_class=HTMLResponse)
def overview(request: Request):
    if not authenticated(request):
        return redirect_login()
    svc = service(request)
    dashboard = svc.dashboard()
    db = svc.db()
    try:
        rejected = _extract_rejected_count(db)
    finally:
        db.close()
    return render(
        request,
        "dashboard.html",
        page="overview",
        dashboard=dashboard,
        attention=attention_rows(dashboard, rejected),
        jobs=svc.jobs()[:5],
    )
