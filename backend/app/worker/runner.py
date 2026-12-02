"""The worker: claim a job, fetch the page, extract with the LLM, save the result."""

import asyncio
import contextlib
import logging
import uuid

from pydantic import ValidationError

from app.core.config import Settings
from app.db.session import SessionLocal
from app.compare.run import compare_prices
from app.extraction.fields import AUTO_FIELDS, FieldSet, is_auto
from app.extraction.llm import LLMError, extract
from app.models import JobKind, ScrapeResult
from app.scraper.fetcher import FetchError, fetch_page
from app.scraper.html_clean import clean_html
from app.scraper.shopify import collection_items
from app.scraper.url_guard import UnsafeURLError
from app.worker import queue

log = logging.getLogger(__name__)


def _in_session(fn, *args):
    with SessionLocal() as db:
        return fn(db, *args)


async def process_job(job: queue.ClaimedJob, settings: Settings) -> None:
    if job.kind == JobKind.COMPARE:
        await process_compare(job, settings)
        return
    log.info("Job %s attempt %d: %s", job.id, job.attempts, job.url)
    try:
        # No fields chosen means "extract everything", with a link for each item.
        fields = AUTO_FIELDS if is_auto(job.fields) else FieldSet(fields=job.fields).fields
        page = await fetch_page(job.url, settings, render_js=job.render_js)
        clean = await asyncio.to_thread(clean_html, page.html, page.url)
        if not clean.text and not clean.json_ld:
            raise FetchError("The page had no readable text")
        llm_settings = (
            settings.model_copy(update={"max_page_chars": settings.auto_max_page_chars}) if is_auto(job.fields) else settings
        )
        feed_items = None
        if is_auto(job.fields):
            # Shopify collection: take the items from the store's own product feed (exact names,
            # prices and links), and only ask the LLM to describe the page.
            feed_items = await collection_items(page.url, settings, section=clean.title.split("|")[0].strip() or None)
            if feed_items:
                fields = {k: v for k, v in AUTO_FIELDS.items() if k != "items"}
        extraction = await extract(fields, clean, page.url, llm_settings)
        if feed_items:
            extraction.data["items"] = feed_items
    except ValidationError:
        await _fail(job.id, "The job's field list is invalid", retryable=False, settings=settings)
    except UnsafeURLError as exc:
        await _fail(job.id, f"Blocked: {exc}", retryable=False, settings=settings)
    except LLMError as exc:
        await _record_usage(job, exc.attempts)
        await _fail(job.id, str(exc), retryable=exc.retryable, settings=settings)
    except FetchError as exc:
        await _fail(job.id, str(exc), retryable=exc.retryable, settings=settings)
    except Exception:  # noqa: BLE001 - one bad job must never kill the worker
        log.exception("Job %s crashed", job.id)
        await _fail(job.id, "Internal error while processing the page", retryable=True, settings=settings)
    else:
        errors = list(extraction.errors)
        if feed_items:
            errors.append(
                f"{len(feed_items)} products read from the store's own product feed (Shopify), "
                "so names, prices and links are exact"
            )
        if extraction.links_fixed:
            errors.append(f"{extraction.links_fixed} item link(s) re-matched to the page link whose URL names that item")
        if extraction.links_removed:
            errors.append(f"{extraction.links_removed} link(s) the model gave were not on the page and were removed")
        result = ScrapeResult(
            data=extraction.data,
            is_valid=extraction.is_valid,
            validation_errors=errors or None,
            llm_model=extraction.model,
            final_url=page.url,
            page_title=clean.title[:500] or None,
            fetch_method=page.method,
            input_tokens=extraction.input_tokens,
            output_tokens=extraction.output_tokens,
            latency_ms=extraction.latency_ms,
        )
        await _record_usage(job, extraction.attempts)
        await asyncio.to_thread(_in_session, queue.mark_succeeded, job.id, result)
        log.info("Job %s succeeded with %s (valid=%s)", job.id, extraction.model, extraction.is_valid)


async def process_compare(job: queue.ClaimedJob, settings: Settings) -> None:
    query = job.query or ""
    log.info("Job %s: price comparison for %r across %s", job.id, query, job.sources)
    try:
        data, results = await compare_prices(query, job.sources or [], settings)
    except Exception:  # noqa: BLE001 - one bad job must never kill the worker
        log.exception("Comparison %s crashed", job.id)
        await _fail(job.id, "Internal error while comparing prices", retryable=True, settings=settings)
        return
    attempts = [a for r in results for a in r.llm_attempts]
    await _record_usage(job, attempts)
    if not any(r.status == "ok" for r in results) and all(r.status in ("failed", "skipped") for r in results):
        reasons = "; ".join(f"{r.name}: {r.message}" for r in results if r.message)
        await _fail(job.id, f"No shop could be searched. {reasons}"[:1000], retryable=False, settings=settings)
        return
    used = [a for a in attempts if a.succeeded]
    result = ScrapeResult(
        data=data,
        is_valid=True,
        validation_errors=None,
        llm_model=used[0].model if used else None,
        final_url=job.url,
        page_title=f"Price comparison: {query}"[:500],
        fetch_method="compare",
        input_tokens=sum(a.input_tokens for a in used),
        output_tokens=sum(a.output_tokens for a in used),
        latency_ms=sum(a.latency_ms for a in used) or None,
    )
    await asyncio.to_thread(_in_session, queue.mark_succeeded, job.id, result)
    log.info("Comparison %s done: %d matching offers", job.id, len(data["offers"]))


async def _record_usage(job: queue.ClaimedJob, attempts: list) -> None:
    try:
        await asyncio.to_thread(_in_session, queue.record_llm_usage, job.user_id, job.id, attempts)
    except Exception:  # noqa: BLE001 - losing a usage row must never fail the job
        log.exception("Could not record LLM usage for job %s", job.id)


async def _fail(job_id: uuid.UUID, message: str, retryable: bool, settings: Settings) -> None:
    log.warning("Job %s failed (retryable=%s): %s", job_id, retryable, message)
    await asyncio.to_thread(_in_session, queue.mark_failed, job_id, message, retryable, settings)


async def run_worker(settings: Settings, stop: asyncio.Event) -> None:
    """Poll for jobs until `stop` is set. Processes one job at a time to keep memory low."""
    log.info("Worker started")
    loops = 0
    while not stop.is_set():
        if loops % 30 == 0:
            with contextlib.suppress(Exception):
                requeued = await asyncio.to_thread(_in_session, queue.recover_stale_jobs, settings)
                if requeued:
                    log.info("Re-queued %d stale jobs", requeued)
        loops += 1
        try:
            job = await asyncio.to_thread(_in_session, queue.claim_next_job)
        except Exception:  # noqa: BLE001 - database blip: wait and try again
            log.exception("Could not claim a job")
            job = None
        if job is None:
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(stop.wait(), timeout=settings.worker_poll_seconds)
            continue
        await process_job(job, settings)
    log.info("Worker stopped")
