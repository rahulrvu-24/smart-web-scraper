from urllib.parse import quote_plus

from fastapi import APIRouter, HTTPException, Request, status

from app.api.deps import CurrentUser, DbSession
from app.api.jobs import _enforce_limits, _get_owned
from app.compare.sources import SOURCES, SOURCES_BY_KEY
from app.core import audit
from app.core.config import get_settings
from app.models import JobKind, ScrapeJob
from app.schemas.job import CompareCreate, CompareSource, JobRead

router = APIRouter(prefix="/compare", tags=["compare"])


def _available(key: str) -> bool:
    return key != "google_shopping" or bool(get_settings().serpapi_api_key)


@router.get("/sources", response_model=list[CompareSource])
def list_sources() -> list[CompareSource]:
    notes = {
        "google_shopping": "Needs a SerpApi key on the server",
        "shopify": "Read through the store's product search (no AI needed)",
        "page": "Search page read by the AI; big marketplaces often block bots",
    }
    out = []
    for s in SOURCES:
        available = _available(s.key)
        note = notes["google_shopping"] if s.key == "google_shopping" and not available else notes[s.kind]
        if s.key == "google_shopping" and available:
            note = "One search covers Amazon, Flipkart, Myntra, AJIO, Nykaa and more"
        out.append(CompareSource(key=s.key, name=s.name, kind=s.kind, available=available, note=note))
    return out


@router.post("", response_model=JobRead, status_code=status.HTTP_202_ACCEPTED)
def create_comparison(body: CompareCreate, db: DbSession, user: CurrentUser, request: Request) -> ScrapeJob:
    unknown = [k for k in body.sources if k not in SOURCES_BY_KEY]
    if unknown:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, detail=f"Unknown shop: {', '.join(unknown)}")
    keys = [k for k in (body.sources or [s.key for s in SOURCES]) if _available(k)]
    if not keys:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, detail="Pick at least one shop that is available")
    _enforce_limits(db, user)
    job = ScrapeJob(
        user_id=user.id,
        kind=JobKind.COMPARE.value,
        query=body.query,
        sources=keys,
        url=f"https://www.google.co.in/search?tbm=shop&q={quote_plus(body.query)}",
        fields={},
    )
    db.add(job)
    db.flush()
    audit.record(db, request, "compare.create", user.id, "scrape_job", job.id, {"query": body.query, "sources": keys})
    db.commit()
    return _get_owned(db, user, job.id)
