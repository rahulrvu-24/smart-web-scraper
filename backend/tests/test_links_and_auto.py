import asyncio
import json

import httpx2 as httpx
import pytest

from app.core.config import Settings
from app.extraction.fields import (
    AUTO_FIELDS,
    FieldSet,
    resolve_links,
    to_json_schema,
    validate_output,
)
from app.extraction.llm import build_user_prompt, extract
from app.scraper.html_clean import clean_html

SETTINGS = Settings(groq_api_key="test-key")
SHOP = """<html><head><title>Hoodies | Shop</title></head><body>
<nav><a href="/account">Account</a></nav>
<h2>New arrivals</h2>
<div class="card"><a href="/products/red-hoodie?variant=3#top"><img alt="Red Hoodie"></a>
  <a href="/products/red-hoodie">Red Hoodie</a><span>₹1,499</span></div>
<div class="card"><a href="https://cdn.shop.example/blue">Blue Hoodie</a><span>₹1,299</span></div>
<a href="javascript:void(0)">Open menu</a><a href="mailto:hi@shop.example">Mail us</a><a href="#reviews">Reviews</a>
</body></html>"""


def test_links_become_short_references_with_absolute_urls():
    page = clean_html(SHOP, "https://shop.example/collections/hoodies")
    assert page.links == {
        "L1": "https://shop.example/products/red-hoodie?variant=3",
        "L2": "https://shop.example/products/red-hoodie",
        "L3": "https://cdn.shop.example/blue",
    }
    assert "[Red Hoodie](L1)" in page.text and "[Blue Hoodie](L3)" in page.text
    # nav is dropped; javascript:, mailto: and #anchors are not links worth keeping
    assert "Account" not in page.text and "javascript" not in page.text and "mailto" not in page.text
    assert "Open menu" in page.text  # the text is still there, just without a link


def test_without_base_url_text_has_no_link_markup():
    page = clean_html(SHOP)
    assert page.links == {} and "](L" not in page.text and "Red Hoodie" in page.text


def test_same_url_is_listed_once():
    html = '<body><a href="/p/1">Shirt</a><a href="/p/1">Shirt again</a></body>'
    page = clean_html(html, "https://s.example/")
    assert page.links == {"L1": "https://s.example/p/1"} and "Shirt again" in page.text


def test_resolve_links_swaps_references_and_drops_invented_urls():
    links = {"L1": "https://s.example/red", "L2": "https://s.example/blue"}
    data = {
        "items": [
            {"name": "Red", "url": "L1"},
            {"name": "Blue", "url": "(L2)"},
            {"name": "Ghost", "url": "L99"},
            {"name": "Made up", "url": "https://s.example/not-on-page"},
            {"name": "Real", "url": "https://s.example/red"},
        ],
        "homepage": "L2",
    }
    out, dropped = resolve_links(data, links)
    assert [i["url"] for i in out["items"]] == [
        "https://s.example/red", "https://s.example/blue", None, None, "https://s.example/red",
    ]
    assert out["homepage"] == "https://s.example/blue" and dropped == 2


def test_urls_from_structured_data_are_trusted():
    ld = '{"@type":"Product","url":"https://s.example/ld-product"}'
    out, dropped = resolve_links({"items": [{"name": "A", "url": "https://s.example/ld-product"}]}, {}, ld)
    assert out["items"][0]["url"] == "https://s.example/ld-product" and dropped == 0


def test_item_list_field_schema_and_validation():
    fields = FieldSet(fields={"products": {"type": "item_list", "description": "all products"}}).fields
    schema = to_json_schema(fields)["properties"]["products"]
    item = schema["items"]
    assert item["required"] == ["name", "price", "url", "section", "details"] and item["additionalProperties"] is False
    good = {"products": [{"name": "Red", "price": 1499, "url": "L1", "section": None, "details": None}]}
    assert validate_output(fields, good)[1] == []
    bad = {"products": [{"name": "Red", "price": "₹1,499", "url": None, "section": None, "details": None}]}
    assert validate_output(fields, bad)[1]


def test_auto_fields_cover_the_whole_page():
    assert set(AUTO_FIELDS) == {"page_title", "page_type", "summary", "items"}
    assert AUTO_FIELDS["items"].type == "item_list"


def _groq(content: dict, seen: list):
    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(json.loads(request.content))
        return httpx.Response(200, json={
            "choices": [{"message": {"content": json.dumps(content)}}],
            "usage": {"prompt_tokens": 50, "completion_tokens": 20},
        })
    return httpx.MockTransport(handler)


def test_extract_everything_returns_real_links():
    page = clean_html(SHOP, "https://shop.example/collections/hoodies")
    answer = {
        "page_title": "Hoodies", "page_type": "product listing", "summary": "Hoodies for sale.",
        "items": [
            {"name": "Red Hoodie", "price": 1499, "url": "L2", "section": "New arrivals", "details": None},
            {"name": "Blue Hoodie", "price": 1299, "url": "L3", "section": "New arrivals", "details": None},
            {"name": "Green Hoodie", "price": 999, "url": "L42", "section": "New arrivals", "details": None},
        ],
    }
    seen: list = []
    result = asyncio.run(extract(AUTO_FIELDS, page, "https://shop.example/collections/hoodies", SETTINGS, transport=_groq(answer, seen)))
    urls = [i["url"] for i in result.data["items"]]
    assert urls == ["https://shop.example/products/red-hoodie", "https://cdn.shop.example/blue", None]
    assert result.is_valid and result.links_removed == 1
    prompt = seen[0]["messages"][1]["content"]
    assert "[Red Hoodie](L2)" in prompt and "items (item_list)" in prompt
    assert "L12" in seen[0]["messages"][0]["content"]  # the system prompt explains link references


def test_prompt_lists_auto_fields():
    page = clean_html(SHOP, "https://shop.example/")
    prompt = build_user_prompt(AUTO_FIELDS, page, "https://shop.example/", 10_000)
    for name in AUTO_FIELDS:
        assert f"- {name} (" in prompt


@pytest.mark.parametrize("fields", [None, {}])
def test_worker_runs_auto_mode_when_no_fields(monkeypatch, session_factory, db, fields):
    from app.extraction.llm import Extraction
    from app.models import JobStatus, ScrapeJob, User
    from app.scraper.fetcher import FetchedPage
    from app.worker import queue, runner

    monkeypatch.setattr(runner, "SessionLocal", session_factory)
    user = User(email="auto@example.com", hashed_password="x")
    db.add(user)
    db.commit()
    job = ScrapeJob(user_id=user.id, url="https://shop.example/", fields=fields or {})
    db.add(job)
    db.commit()

    async def fetch(url, settings, render_js=False, allow_browser=True):
        return FetchedPage(url=url, status_code=200, html=SHOP, method="http")

    seen = {}

    async def fake_extract(fields_used, page, url, settings):
        seen["fields"], seen["links"] = fields_used, page.links
        return Extraction(data={"items": []}, is_valid=True, errors=[], model="m", links_removed=2)

    monkeypatch.setattr(runner, "fetch_page", fetch)
    monkeypatch.setattr(runner, "extract", fake_extract)
    with session_factory() as s:
        claimed = queue.claim_next_job(s)
    asyncio.run(runner.process_job(claimed, SETTINGS))
    assert seen["fields"] is AUTO_FIELDS and seen["links"]
    with session_factory() as s:
        saved = s.get(ScrapeJob, job.id)
        assert saved.status == JobStatus.SUCCEEDED
        assert "2 link(s)" in saved.result.validation_errors[0]


def test_shifted_item_links_are_realigned_by_url_name():
    from app.extraction.fields import realign_item_links

    base = "https://thehouseofrare.com/products/"
    slugs = ["phantom-mens-sneaker-multi", "phantom-mens-sneaker-grey", "aron-mens-sneaker-black", "oslo-mens-sneaker-brown"]
    links = {f"L{i}": base + s for i, s in enumerate(slugs)}
    data = {"items": [  # each name paired with the NEXT product's link, as the model did on a real grid
        {"name": "Men's Dual Tone Perforated Trainers - Phantom - Multi", "url": base + slugs[0]},
        {"name": "Men's Dual Tone Perforated Trainers - Phantom - Grey", "url": base + slugs[2]},
        {"name": "Men's Sleek Varsity Trainers - Aron - Black", "url": base + slugs[3]},
        {"name": "Men's Contrast Double Stitch Suede Trainers - Oslo - Brown", "url": None},
        {"name": "Gift card", "url": "https://thehouseofrare.com/pages/gift"},
    ]}
    out, fixed = realign_item_links(data, links)
    assert [i["url"] for i in out["items"]][:4] == [base + s for s in slugs]
    assert out["items"][4]["url"] == "https://thehouseofrare.com/pages/gift"  # nothing better: left alone
    assert fixed == 3


def test_realign_leaves_links_without_readable_urls_alone():
    from app.extraction.fields import realign_item_links

    data = {"items": [{"name": "Blue Shirt", "url": "https://s.example/p/123"}]}
    out, fixed = realign_item_links(data, {"L1": "https://s.example/p/123", "L2": "https://s.example/p/456"})
    assert out["items"][0]["url"] == "https://s.example/p/123" and fixed == 0
