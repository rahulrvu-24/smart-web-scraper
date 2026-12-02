import asyncio
import json

import pytest

from app.core.config import Settings
from app.extraction.fields import resolve_links
from app.scraper import shopify
from app.scraper.fetcher import FetchedPage, FetchError

SETTINGS = Settings(groq_api_key="k")
FEED = {"products": [
    {"title": "Rare Rabbit Men&#39;s Painter Green Shirt", "handle": "painter-green", "product_type": "Shirt",
     "variants": [{"price": "2999.00", "available": True, "option1": "M"}, {"price": "2799.00", "available": True, "option1": "L"}]},
    {"title": "Sold Out Tee", "handle": "sold-tee", "product_type": "", "variants": [{"price": "999.00", "available": False, "option1": "S"}]},
    {"title": "", "handle": "no-name"},
]}


@pytest.mark.parametrize(("url", "feed"), [
    ("https://thehouseofrare.com/collections/rr-sale-aug?source=google&medium=adwords",
     "https://thehouseofrare.com/collections/rr-sale-aug/products.json?limit=100"),
    ("https://shop.example/en-in/collections/hoodies/", "https://shop.example/en-in/collections/hoodies/products.json?limit=100"),
    ("https://shop.example/products/red-hoodie", None),
    ("https://shop.example/", None),
])
def test_collection_feed_url(url, feed):
    assert shopify.collection_feed_url(url) == feed


def test_collection_items_read_exact_names_prices_and_links(monkeypatch):
    async def fake_fetch_http(url, settings, transport=None, want_json=False):
        assert want_json and url.endswith("/collections/rr-sale-aug/products.json?limit=100")
        return FetchedPage(url=url, status_code=200, html=json.dumps(FEED), method="http")

    monkeypatch.setattr(shopify, "fetch_http", fake_fetch_http)
    items = asyncio.run(shopify.collection_items("https://thehouseofrare.com/collections/rr-sale-aug?x=1", SETTINGS, "Sale"))
    assert items == [
        {"name": "Rare Rabbit Men's Painter Green Shirt", "price": 2799.0, "url": "https://thehouseofrare.com/products/painter-green",
         "section": "Sale", "details": "Shirt, sizes M/L"},
        {"name": "Sold Out Tee", "price": 999.0, "url": "https://thehouseofrare.com/products/sold-tee", "section": "Sale",
         "details": "sold out"},
    ]


@pytest.mark.parametrize("response", [FetchError("Site returned HTTP 404"), "not json", json.dumps({"products": []})])
def test_collection_items_returns_none_when_not_shopify(monkeypatch, response):
    async def fake_fetch_http(url, settings, transport=None, want_json=False):
        if isinstance(response, Exception):
            raise response
        return FetchedPage(url=url, status_code=200, html=response, method="http")

    monkeypatch.setattr(shopify, "fetch_http", fake_fetch_http)
    assert asyncio.run(shopify.collection_items("https://s.example/collections/x", SETTINGS)) is None


def test_html_entities_in_extracted_text_are_decoded():
    out, _ = resolve_links({"items": [{"name": "Men&#39;s Shirt &amp; Tie", "url": None}]}, {})
    assert out["items"][0]["name"] == "Men's Shirt & Tie"


def test_worker_uses_the_feed_for_items(monkeypatch, session_factory, db):
    from app.extraction.fields import AUTO_FIELDS
    from app.extraction.llm import Extraction
    from app.models import JobStatus, ScrapeJob, User
    from app.worker import queue, runner

    monkeypatch.setattr(runner, "SessionLocal", session_factory)
    user = User(email="feed@example.com", hashed_password="x")
    db.add(user)
    db.commit()
    job = ScrapeJob(user_id=user.id, url="https://thehouseofrare.com/collections/rr-sale-aug", fields={})
    db.add(job)
    db.commit()
    html = "<html><head><title>RR Sale | Rare Rabbit</title></head><body><h1>Sale</h1></body></html>"

    async def fetch(url, settings, render_js=False):
        return FetchedPage(url=url, status_code=200, html=html, method="http")

    async def feed(url, settings, section=None):
        assert section == "RR Sale"
        return [{"name": "Shirt", "price": 2799.0, "url": "https://thehouseofrare.com/products/s", "section": section, "details": None}]

    seen = {}

    async def fake_extract(fields, page, url, settings):
        seen["fields"] = set(fields)
        return Extraction(data={"page_title": "RR Sale", "page_type": "product listing", "summary": "Sale."},
                          is_valid=True, errors=[], model="m")

    monkeypatch.setattr(runner, "fetch_page", fetch)
    monkeypatch.setattr(runner, "collection_items", feed)
    monkeypatch.setattr(runner, "extract", fake_extract)
    with session_factory() as s:
        claimed = queue.claim_next_job(s)
    asyncio.run(runner.process_job(claimed, SETTINGS))
    assert seen["fields"] == set(AUTO_FIELDS) - {"items"}  # the LLM only describes the page
    with session_factory() as s:
        saved = s.get(ScrapeJob, job.id)
        assert saved.status == JobStatus.SUCCEEDED
        assert saved.result.data["items"][0]["url"] == "https://thehouseofrare.com/products/s"
        assert "product feed" in saved.result.validation_errors[0]
