"""The shops a price comparison can search, and how to read each one.

Three kinds of source:
- google_shopping: one SerpApi call returns offers from Amazon, Flipkart, Myntra, AJIO,
  Nykaa and other sellers that list on Google Shopping (India). Needs SERPAPI_API_KEY.
- shopify: brand stores on Shopify answer /search/suggest.json with clean product data,
  so no LLM is needed. If that fails we fall back to reading the search page.
- page: fetch the shop's own search page and let the LLM pick out products and links.
  Big marketplaces often block this (HTTP 403 or a captcha page), which is reported as-is.
"""

import asyncio
import json
import re
import time
from dataclasses import asdict, dataclass, field
from typing import Any, Literal
from urllib.parse import quote, quote_plus, urljoin, urlsplit

import httpx2 as httpx

from app.core.config import Settings
from app.extraction.fields import FieldSpec
from app.extraction.llm import LLMAttempt, LLMError, extract
from app.scraper.fetcher import FetchError, fetch_http, fetch_page
from app.scraper.html_clean import clean_html

SourceKind = Literal["google_shopping", "shopify", "page"]


@dataclass(frozen=True)
class Source:
    key: str
    name: str
    kind: SourceKind
    url: str = ""  # store home page (shopify) or search URL template with {q} / {slug} (page)


SOURCES: list[Source] = [
    Source("google_shopping", "Google Shopping (Amazon, Flipkart, Myntra, AJIO, Nykaa…)", "google_shopping"),
    Source("bonkers_corner", "Bonkers Corner", "shopify", "https://www.bonkerscorner.com"),
    Source("house_of_rare", "Rare Rabbit", "shopify", "https://thehouseofrare.com"),
    Source("powerlook", "Powerlook", "shopify", "https://www.powerlook.in"),
    Source("amazon", "Amazon.in", "page", "https://www.amazon.in/s?k={q}"),
    Source("flipkart", "Flipkart", "page", "https://www.flipkart.com/search?q={q}"),
    Source("myntra", "Myntra", "page", "https://www.myntra.com/{slug}?rawQuery={q}"),
    Source("ajio", "AJIO", "page", "https://www.ajio.com/search/?text={q}"),
    Source("nykaa_fashion", "Nykaa Fashion", "page", "https://www.nykaafashion.com/catalogsearch/result/?q={q}"),
]
SOURCES_BY_KEY = {s.key: s for s in SOURCES}
FOREIGN_CURRENCY = re.compile(r"[$€£]|USD|EUR|GBP")
SHOPIFY_LIMIT = 10
LLM_BUSY_WAIT_SECONDS = 20


@dataclass
class Offer:
    source: str  # source key
    store: str  # who sells it, e.g. "Myntra" or "Bonkers Corner"
    title: str
    price: float  # rupees
    url: str | None
    image: str | None = None
    match: float = 0.0  # 0..1, how well the title matches the search

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class SourceResult:
    key: str
    name: str
    status: Literal["ok", "empty", "blocked", "failed", "skipped"]
    offers: list[Offer] = field(default_factory=list)
    message: str | None = None
    method: str | None = None  # how it was read: "serpapi", "shopify_json", "page_llm"
    llm_attempts: list[LLMAttempt] = field(default_factory=list)

    def summary(self) -> dict[str, Any]:
        return {
            "key": self.key,
            "name": self.name,
            "status": self.status,
            "offers": len(self.offers),
            "message": self.message,
            "method": self.method,
        }


def _strip_query(url: str) -> str:
    parts = urlsplit(url)
    return parts._replace(query="", fragment="").geturl()


def _rupees(value: Any) -> float | None:
    if isinstance(value, (int, float)):
        return float(value) if value > 0 else None
    if isinstance(value, str):
        if FOREIGN_CURRENCY.search(value):
            return None
        digits = re.sub(r"[^\d.]", "", value.replace(",", ""))
        try:
            number = float(digits)
        except ValueError:
            return None
        return number if number > 0 else None
    return None


# ---------- Google Shopping via SerpApi ----------

_cache: dict[str, tuple[float, list[Offer]]] = {}


async def google_shopping(
    query: str, settings: Settings, transport: httpx.AsyncBaseTransport | None = None
) -> list[Offer]:
    if not settings.serpapi_api_key:
        raise FetchError("No SERPAPI_API_KEY set on the server, so Google Shopping was skipped")
    cache_key = query.lower().strip()
    hit = _cache.get(cache_key)
    if hit and time.monotonic() - hit[0] < settings.compare_cache_seconds:
        return [Offer(**o.to_dict()) for o in hit[1]]  # copies: callers set .match

    params = {
        "engine": "google_shopping",
        "q": query,
        "gl": "in",
        "hl": "en",
        "google_domain": "google.co.in",
        "api_key": settings.serpapi_api_key,
    }
    try:
        async with httpx.AsyncClient(timeout=30, transport=transport) as client:
            response = await client.get(f"{settings.serpapi_base_url}/search.json", params=params)
    except httpx.TimeoutException:
        raise FetchError("Google Shopping took too long to respond", retryable=True)
    except httpx.TransportError as exc:
        raise FetchError(f"Could not reach SerpApi ({type(exc).__name__})", retryable=True)
    try:
        payload = response.json()
    except ValueError:
        payload = {}
    if response.status_code == 401:
        raise FetchError("The SerpApi key was rejected (check SERPAPI_API_KEY)")
    if response.status_code == 429:
        raise FetchError("SerpApi search quota used up for now")
    if response.status_code >= 400 or payload.get("error"):
        message = str(payload.get("error") or f"HTTP {response.status_code}")
        if "hasn't returned any results" in message:
            return []
        raise FetchError(f"SerpApi: {message[:200]}")

    offers: list[Offer] = []
    for row in payload.get("shopping_results") or []:
        price = row.get("extracted_price")
        if FOREIGN_CURRENCY.search(str(row.get("price", ""))):
            continue
        price = _rupees(price) if price is not None else _rupees(row.get("price"))
        title = (row.get("title") or "").strip()
        if not price or not title:
            continue
        offers.append(
            Offer(
                source="google_shopping",
                store=(row.get("source") or "Google Shopping").strip(),
                title=title,
                price=price,
                url=row.get("link") or row.get("product_link"),
                image=row.get("thumbnail"),
            )
        )
    _cache[cache_key] = (time.monotonic(), offers)
    return [Offer(**o.to_dict()) for o in offers]


# ---------- Shopify stores ----------


async def shopify_json(source: Source, query: str, settings: Settings) -> list[Offer]:
    url = (
        f"{source.url}/search/suggest.json?q={quote_plus(query)}"
        f"&resources[type]=product&resources[limit]={SHOPIFY_LIMIT}"
    )
    page = await fetch_http(url, settings, want_json=True)
    try:
        products = json.loads(page.html)["resources"]["results"]["products"]
    except (ValueError, KeyError, TypeError):
        raise FetchError("The store's product search didn't return the usual Shopify data")
    offers = []
    for p in products:
        price = _rupees(p.get("price"))
        title = (p.get("title") or "").strip()
        if not price or not title or p.get("available") is False:
            continue
        image = p.get("image") or (p.get("featured_image") or {}).get("url")
        if isinstance(image, str) and image.startswith("//"):
            image = "https:" + image
        offers.append(
            Offer(
                source=source.key,
                store=source.name,
                title=title,
                price=price,
                url=_strip_query(urljoin(source.url + "/", p.get("url") or "")),
                image=image if isinstance(image, str) else None,
            )
        )
    return offers


# ---------- any search page, read by the LLM ----------

PRODUCTS_FIELD = {
    "products": FieldSpec(
        type="item_list",
        description=(
            "Every product in the search results, in order: product name, current selling price in rupees "
            "as a plain number, and its link reference. Skip ads for other categories, banners and filters."
        ),
    )
}


def search_url(source: Source, query: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", query.lower()).strip("-")
    return source.url.replace("{q}", quote_plus(query)).replace("{slug}", quote(slug))


async def page_llm(
    source: Source, url: str, settings: Settings, attempts_out: list[LLMAttempt]
) -> list[Offer]:
    page = await fetch_page(url, settings, allow_browser=False)
    clean = clean_html(page.html, page.url)
    if len(clean.text) < 200:
        raise FetchError("The search page came back almost empty (likely blocked for bots)")
    # Comparisons can call the LLM for several shops in the same minute, so each call is kept small.
    small = settings.model_copy(
        update={"max_page_chars": settings.compare_max_page_chars, "llm_request_token_budget": settings.compare_token_budget}
    )
    for attempt in (1, 2):
        try:
            extraction = await extract(PRODUCTS_FIELD, clean, page.url, small)
            break
        except LLMError as exc:
            attempts_out.extend(exc.attempts)
            if attempt == 2 or not exc.retryable:
                raise
            await asyncio.sleep(LLM_BUSY_WAIT_SECONDS)  # per-minute token limit: wait for it to refill
    attempts_out.extend(extraction.attempts)
    offers = []
    for item in extraction.data.get("products") or []:
        price = _rupees(item.get("price"))
        name = (item.get("name") or "").strip()
        if price and name:
            offers.append(Offer(source=source.key, store=source.name, title=name, price=price, url=item.get("url")))
    return offers
