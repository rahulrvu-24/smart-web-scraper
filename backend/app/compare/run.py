"""Run a price comparison: ask every chosen shop at once, keep matching offers, sort by price."""

import asyncio
import logging
import re
from typing import Any
from urllib.parse import quote_plus

from app.compare.sources import (
    SOURCES_BY_KEY,
    Offer,
    Source,
    SourceResult,
    google_shopping,
    page_llm,
    search_url,
    shopify_json,
)
from app.core.config import Settings
from app.extraction.llm import LLMError
from app.scraper.fetcher import FetchError
from app.scraper.url_guard import UnsafeURLError

log = logging.getLogger(__name__)

SOURCE_TIMEOUT_SECONDS = 150  # includes waiting for a turn at the LLM
MATCH_THRESHOLD = 0.6
# Words that say little about which product it is.
STOP_WORDS = {"for", "men", "mens", "man", "women", "womens", "the", "a", "an", "with", "and", "in", "of", "buy", "online", "new"}
BLOCK_HINTS = ("403", "401", "blocked", "captcha", "almost empty")


def _tokens(text: str) -> list[str]:
    text = re.sub(r"(?<=\w)-(?=\w)", "", text.lower())  # t-shirt -> tshirt
    words = re.findall(r"[a-z0-9]+", text)
    return [w[:-1] if len(w) > 4 and w.endswith("s") else w for w in words]  # hoodies -> hoodie


def match_score(query: str, title: str) -> float:
    """Share of the search's meaningful words that appear in the offer's title."""
    wanted = [w for w in _tokens(query) if w not in STOP_WORDS] or _tokens(query)
    if not wanted:
        return 0.0
    have = set(_tokens(title))
    found = sum(1 for w in wanted if w in have or (len(w) >= 4 and any(h.startswith(w) or w.startswith(h) for h in have if len(h) >= 4)))
    return round(found / len(wanted), 2)


async def _run_source(source: Source, query: str, settings: Settings, llm_slots: asyncio.Semaphore) -> SourceResult:
    result = SourceResult(key=source.key, name=source.name, status="ok")
    try:
        if source.kind == "google_shopping":
            if not settings.serpapi_api_key:
                result.status, result.message = "skipped", "No SerpApi key configured on the server"
                return result
            result.method = "serpapi"
            result.offers = await google_shopping(query, settings)
        elif source.kind == "shopify":
            try:
                result.method = "shopify_json"
                result.offers = await shopify_json(source, query, settings)
            except FetchError as exc:
                log.info("%s: Shopify search failed (%s); reading the search page instead", source.key, exc)
                result.method = "page_llm"
                async with llm_slots:
                    result.offers = await page_llm(
                        source, f"{source.url}/search?q={quote_plus(query)}&type=product", settings, result.llm_attempts
                    )
        else:
            result.method = "page_llm"
            async with llm_slots:
                result.offers = await page_llm(source, search_url(source, query), settings, result.llm_attempts)
    except (FetchError, UnsafeURLError, LLMError) as exc:
        message = str(exc)
        result.status = "blocked" if any(h in message.lower() for h in BLOCK_HINTS) else "failed"
        result.message = message[:300]
        return result
    except Exception as exc:
        log.exception("Source %s crashed", source.key)
        result.status, result.message = "failed", f"Unexpected error ({type(exc).__name__})"
        return result
    if not result.offers:
        result.status, result.message = "empty", "No products found for this search"
    return result


async def compare_prices(query: str, source_keys: list[str], settings: Settings) -> tuple[dict[str, Any], list[SourceResult]]:
    sources = [SOURCES_BY_KEY[k] for k in source_keys if k in SOURCES_BY_KEY]
    llm_slots = asyncio.Semaphore(1)  # LLM calls share a per-minute token limit: one at a time

    async def bounded(source: Source) -> SourceResult:
        try:
            return await asyncio.wait_for(_run_source(source, query, settings, llm_slots), SOURCE_TIMEOUT_SECONDS)
        except TimeoutError:
            return SourceResult(key=source.key, name=source.name, status="failed", message="Took too long to answer")

    results = await asyncio.gather(*(bounded(s) for s in sources))

    offers: list[Offer] = []
    seen: set[tuple[str, str, float]] = set()
    for r in results:
        for offer in r.offers:
            key = (offer.store.lower(), offer.title.lower(), offer.price)
            if key in seen:
                continue
            seen.add(key)
            offer.match = match_score(query, offer.title)
            offers.append(offer)
    matched = sorted((o for o in offers if o.match >= MATCH_THRESHOLD), key=lambda o: (o.price, -o.match))
    others = sorted((o for o in offers if o.match < MATCH_THRESHOLD), key=lambda o: (-o.match, o.price))
    data = {
        "query": query,
        "best_offer": matched[0].to_dict() if matched else None,
        "offers": [o.to_dict() for o in matched],
        "other_offers": [o.to_dict() for o in others[:30]],
        "stores_compared": len({o.store.lower() for o in matched}),
        "sources": [r.summary() for r in results],
    }
    return data, list(results)
