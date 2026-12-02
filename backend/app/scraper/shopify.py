"""Exact product data for Shopify store pages.

Every Shopify store publishes its collections as JSON at /collections/<handle>/products.json:
name, price and handle (which gives the product link) for each product. When a page is a
Shopify collection, reading that feed is exact and costs no LLM tokens, so "extract everything"
uses it for the items and only asks the LLM to describe the page.
"""

import html
import json
import re
from typing import Any
from urllib.parse import urlsplit

from app.core.config import Settings
from app.scraper.fetcher import FetchError, fetch_http
from app.scraper.url_guard import UnsafeURLError

COLLECTION_PATH = re.compile(r"^(/[a-z]{2}(?:-[a-z]{2})?)?/collections/([^/?#]+)/?$", re.IGNORECASE)
FEED_LIMIT = 100


def collection_feed_url(page_url: str) -> str | None:
    parts = urlsplit(page_url)
    match = COLLECTION_PATH.match(parts.path)
    if not match:
        return None
    prefix = match.group(1) or ""
    return f"{parts.scheme}://{parts.netloc}{prefix}/collections/{match.group(2)}/products.json?limit={FEED_LIMIT}"


def _item(product: dict[str, Any], origin: str, section: str | None) -> dict[str, Any] | None:
    title = html.unescape(str(product.get("title") or "")).strip()
    handle = product.get("handle")
    if not title or not handle:
        return None
    variants = product.get("variants") or []
    prices = []
    for v in variants:
        try:
            prices.append(float(v.get("price")))
        except (TypeError, ValueError):
            continue
    in_stock = any(v.get("available") for v in variants) if variants else None
    details = [str(product.get("product_type") or "").strip()]
    sizes = [str(v.get("option1")) for v in variants if v.get("option1") and v.get("available")]
    if sizes and len(sizes) <= 8:
        details.append("sizes " + "/".join(dict.fromkeys(sizes)))
    if in_stock is False:
        details.append("sold out")
    return {
        "name": title,
        "price": min(prices) if prices else None,
        "url": f"{origin}/products/{handle}",
        "section": section,
        "details": ", ".join(d for d in details if d) or None,
    }


async def collection_items(page_url: str, settings: Settings, section: str | None = None) -> list[dict[str, Any]] | None:
    """Items from the store's product feed, or None if this isn't a readable Shopify collection."""
    feed = collection_feed_url(page_url)
    if not feed:
        return None
    try:
        page = await fetch_http(feed, settings, want_json=True)
        products = json.loads(page.html).get("products")
    except (FetchError, UnsafeURLError, ValueError, AttributeError):
        return None
    if not isinstance(products, list) or not products:
        return None
    parts = urlsplit(page_url)
    origin = f"{parts.scheme}://{parts.netloc}"
    items = [i for p in products if isinstance(p, dict) and (i := _item(p, origin, section))]
    return items or None
