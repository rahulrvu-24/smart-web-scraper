import asyncio
import json

import httpx2 as httpx
import pytest

from app.compare import run as compare_run
from app.compare import sources
from app.compare.sources import SOURCES_BY_KEY, Offer
from app.core.config import Settings
from app.extraction.llm import Extraction, LLMAttempt
from app.scraper.fetcher import FetchedPage, FetchError
from tests.conftest import register_and_login

SETTINGS = Settings(groq_api_key="test-key", serpapi_api_key="serp-key")


@pytest.fixture(autouse=True)
def _clear_cache():
    sources._cache.clear()


# ---------- matching ----------

@pytest.mark.parametrize(
    ("title", "expected"),
    [
        ("Bonkers Corner Black Oversized T-Shirt for Men", 1.0),
        ("BONKERS CORNER black oversized tshirts", 1.0),
        ("Black Oversized Tshirt", 0.6),  # brand missing: still a match
        ("Blue Denim Jeans", 0.0),
    ],
)
def test_match_score(title, expected):
    assert compare_run.match_score("bonkers corner black oversized t-shirt", title) == expected


# ---------- Google Shopping ----------

SERP = {
    "shopping_results": [
        {"title": "Black Oversized T-Shirt", "price": "₹799.00", "extracted_price": 799.0, "source": "Myntra",
         "link": "https://www.myntra.com/p/1", "thumbnail": "https://img/1"},
        {"title": "Black Oversized T-Shirt", "price": "$12.00", "extracted_price": 12.0, "source": "eBay"},
        {"title": "Black Oversized T-Shirt", "price": "₹649", "extracted_price": 649, "source": "Amazon.in",
         "product_link": "https://www.google.co.in/shopping/product/9"},
        {"title": "", "extracted_price": 100, "source": "Junk"},
    ]
}


def test_google_shopping_parses_rupee_offers_and_caches(monkeypatch):
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.url)
        return httpx.Response(200, json=SERP)

    transport = httpx.MockTransport(handler)
    offers = asyncio.run(sources.google_shopping("black oversized t-shirt", SETTINGS, transport=transport))
    assert [(o.store, o.price) for o in offers] == [("Myntra", 799.0), ("Amazon.in", 649.0)]
    assert offers[1].url == "https://www.google.co.in/shopping/product/9"
    params = dict(calls[0].params)
    assert params["gl"] == "in" and params["engine"] == "google_shopping" and params["api_key"] == "serp-key"
    asyncio.run(sources.google_shopping("Black oversized T-shirt ", SETTINGS, transport=transport))
    assert len(calls) == 1  # second search came from the cache


@pytest.mark.parametrize(
    ("status", "body", "message"),
    [(401, {"error": "Invalid API key"}, "rejected"), (429, {}, "quota"), (200, {"error": "Something broke"}, "Something broke")],
)
def test_google_shopping_errors(status, body, message):
    transport = httpx.MockTransport(lambda r: httpx.Response(status, json=body))
    with pytest.raises(FetchError, match=message):
        asyncio.run(sources.google_shopping("x shirt", SETTINGS, transport=transport))


def test_google_shopping_no_results_is_not_an_error():
    body = {"error": "Google hasn't returned any results for this query."}
    transport = httpx.MockTransport(lambda r: httpx.Response(200, json=body))
    assert asyncio.run(sources.google_shopping("zzz", SETTINGS, transport=transport)) == []


# ---------- Shopify ----------

def test_shopify_json_reads_products(monkeypatch):
    payload = {"resources": {"results": {"products": [
        {"title": "Flame Boy Oversized T-shirt", "price": "1299.00", "url": "/products/flame-boy?_pos=1&_sid=a",
         "image": "//cdn.shopify.com/flame.jpg", "available": True},
        {"title": "Sold Out Tee", "price": "999.00", "url": "/products/sold", "available": False},
    ]}}}
    seen = {}

    async def fake_fetch_http(url, settings, transport=None, want_json=False):
        seen["url"], seen["json"] = url, want_json
        return FetchedPage(url=url, status_code=200, html=json.dumps(payload), method="http")

    monkeypatch.setattr(sources, "fetch_http", fake_fetch_http)
    offers = asyncio.run(sources.shopify_json(SOURCES_BY_KEY["bonkers_corner"], "oversized t-shirt", SETTINGS))
    assert seen["json"] and "search/suggest.json?q=oversized+t-shirt" in seen["url"]
    assert len(offers) == 1
    assert offers[0].url == "https://www.bonkerscorner.com/products/flame-boy"
    assert offers[0].image == "https://cdn.shopify.com/flame.jpg" and offers[0].price == 1299.0


def test_search_url_templates():
    assert sources.search_url(SOURCES_BY_KEY["myntra"], "Black Hoodie") == "https://www.myntra.com/black-hoodie?rawQuery=Black+Hoodie"
    assert sources.search_url(SOURCES_BY_KEY["amazon"], "red & blue") == "https://www.amazon.in/s?k=red+%26+blue"


def test_page_llm_turns_items_into_offers(monkeypatch):
    html = '<body>' + "<p>filler text for the search results page</p>" * 10 + '<a href="/dp/1">Black Tee</a> ₹499</body>'

    async def fake_fetch_page(url, settings, render_js=False, allow_browser=True):
        assert allow_browser is False  # no headless Chromium fan-out during comparisons
        return FetchedPage(url=url, status_code=200, html=html, method="http")

    async def fake_extract(fields, page, url, settings):
        assert settings.max_page_chars == SETTINGS.compare_max_page_chars
        att = [LLMAttempt(model="m", mode="json_schema", succeeded=True, input_tokens=30, output_tokens=9)]
        data = {"products": [
            {"name": "Black Tee", "price": 499, "url": "https://www.amazon.in/dp/1"},
            {"name": "No price", "price": None, "url": None},
        ]}
        return Extraction(data=data, is_valid=True, errors=[], model="m", attempts=att)

    monkeypatch.setattr(sources, "fetch_page", fake_fetch_page)
    monkeypatch.setattr(sources, "extract", fake_extract)
    attempts: list = []
    offers = asyncio.run(sources.page_llm(SOURCES_BY_KEY["amazon"], "https://www.amazon.in/s?k=tee", SETTINGS, attempts))
    assert [(o.title, o.price, o.store) for o in offers] == [("Black Tee", 499.0, "Amazon.in")] and len(attempts) == 1


# ---------- the whole comparison ----------

def _stub_sources(monkeypatch):
    async def fake_google(query, settings, transport=None):
        return [
            Offer("google_shopping", "Myntra", "Black Oversized T-Shirt", 799.0, "https://myntra/1"),
            Offer("google_shopping", "Amazon.in", "Black Oversized T-Shirt Cotton", 649.0, "https://amazon/1"),
            Offer("google_shopping", "Flipkart", "Blue Jeans", 499.0, "https://fk/1"),
        ]

    async def fake_shopify(source, query, settings):
        if source.key == "powerlook":
            raise FetchError("Site returned HTTP 404")
        return [Offer(source.key, source.name, "Black Oversized T-shirt", 1299.0, f"https://{source.key}/p")]

    async def fake_page(source, url, settings, attempts_out):
        if source.key == "amazon":
            raise FetchError("Site returned HTTP 403")
        attempts_out.append(LLMAttempt(model="m", mode="json_schema", succeeded=True, input_tokens=100, output_tokens=10))
        return []

    monkeypatch.setattr(compare_run, "google_shopping", fake_google)
    monkeypatch.setattr(compare_run, "shopify_json", fake_shopify)
    monkeypatch.setattr(compare_run, "page_llm", fake_page)


def test_compare_ranks_matching_offers_by_price(monkeypatch):
    _stub_sources(monkeypatch)
    keys = ["google_shopping", "bonkers_corner", "powerlook", "amazon"]
    data, _ = asyncio.run(compare_run.compare_prices("black oversized t-shirt", keys, SETTINGS))
    assert [o["store"] for o in data["offers"]] == ["Amazon.in", "Myntra", "Bonkers Corner"]
    assert data["best_offer"]["price"] == 649.0 and data["stores_compared"] == 3
    assert [o["title"] for o in data["other_offers"]] == ["Blue Jeans"]
    status = {s["key"]: s["status"] for s in data["sources"]}
    # powerlook's Shopify search failed, so its search page was tried instead (and found nothing)
    assert status == {"google_shopping": "ok", "bonkers_corner": "ok", "powerlook": "empty", "amazon": "blocked"}
    assert {s["key"]: s["method"] for s in data["sources"]}["powerlook"] == "page_llm"


def test_google_shopping_is_skipped_without_a_key(monkeypatch):
    _stub_sources(monkeypatch)
    data, _ = asyncio.run(compare_run.compare_prices("tee", ["google_shopping"], Settings(groq_api_key="k")))
    assert data["sources"][0]["status"] == "skipped" and data["best_offer"] is None


# ---------- API + worker ----------

def test_compare_api_creates_a_compare_job(client, monkeypatch):
    monkeypatch.setattr("app.api.compare.get_settings", lambda: Settings(serpapi_api_key=""))
    auth = register_and_login(client)
    shops = client.get("/compare/sources", headers=auth).json()
    google = next(s for s in shops if s["key"] == "google_shopping")
    assert google["available"] is False and any(s["key"] == "bonkers_corner" and s["available"] for s in shops)

    response = client.post("/compare", json={"query": "  black   hoodie ", "sources": []}, headers=auth)
    assert response.status_code == 202
    job = response.json()
    assert job["kind"] == "compare" and job["query"] == "black hoodie" and job["status"] == "queued"
    assert job["url"].startswith("https://www.google.co.in/search?tbm=shop&q=black+hoodie")

    assert client.post("/compare", json={"query": "x"}, headers=auth).status_code == 422
    assert client.post("/compare", json={"query": "hoodie", "sources": ["nope"]}, headers=auth).status_code == 422
    only_google = client.post("/compare", json={"query": "hoodie", "sources": ["google_shopping"]}, headers=auth)
    assert only_google.status_code == 422
    activity = client.get("/activity", headers=auth).json()
    assert any(a["action"] == "compare.create" for a in activity)


def test_worker_saves_comparison_result(monkeypatch, session_factory, db):
    from app.models import JobStatus, LLMUsageLog, ScrapeJob, User
    from app.worker import queue, runner

    _stub_sources(monkeypatch)
    monkeypatch.setattr(runner, "SessionLocal", session_factory)
    user = User(email="cmp@example.com", hashed_password="x")
    db.add(user)
    db.commit()
    job = ScrapeJob(user_id=user.id, kind="compare", query="black oversized t-shirt",
                    sources=["google_shopping", "bonkers_corner", "flipkart"], url="https://g/", fields={})
    db.add(job)
    db.commit()
    with session_factory() as s:
        claimed = queue.claim_next_job(s)
    assert claimed.kind == "compare" and claimed.sources == ["google_shopping", "bonkers_corner", "flipkart"]
    asyncio.run(runner.process_job(claimed, SETTINGS))
    with session_factory() as s:
        saved = s.get(ScrapeJob, job.id)
        assert saved.status == JobStatus.SUCCEEDED
        assert saved.result.fetch_method == "compare" and saved.result.data["best_offer"]["store"] == "Amazon.in"
        assert saved.result.input_tokens == 100 and saved.result.page_title.startswith("Price comparison")
        assert s.query(LLMUsageLog).filter_by(job_id=job.id).count() == 1


def test_worker_fails_comparison_when_no_shop_works(monkeypatch, session_factory, db):
    from app.models import JobStatus, ScrapeJob, User
    from app.worker import queue, runner

    monkeypatch.setattr(runner, "SessionLocal", session_factory)
    user = User(email="cmp2@example.com", hashed_password="x")
    db.add(user)
    db.commit()
    job = ScrapeJob(user_id=user.id, kind="compare", query="tee", sources=["google_shopping"], url="https://g/", fields={})
    db.add(job)
    db.commit()
    with session_factory() as s:
        claimed = queue.claim_next_job(s)
    asyncio.run(runner.process_job(claimed, Settings(groq_api_key="k", job_max_attempts=1)))
    with session_factory() as s:
        saved = s.get(ScrapeJob, job.id)
        assert saved.status == JobStatus.FAILED and "No shop could be searched" in saved.error_message
