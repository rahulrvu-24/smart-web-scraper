"""Turn raw HTML into compact text an LLM can read cheaply."""

import json
import re
from dataclasses import dataclass, field
from urllib.parse import urldefrag, urljoin, urlparse

from bs4 import BeautifulSoup

DROP_TAGS = ["script", "style", "noscript", "svg", "iframe", "template", "canvas", "form", "nav", "footer"]
MAX_JSON_LD_CHARS = 6_000
MAX_LINKS = 400
MAX_URL_CHARS = 1_000
LINK_REF = re.compile(r"^L\d+$")


@dataclass
class CleanPage:
    title: str
    text: str
    json_ld: str  # schema.org data many shops embed: often the most reliable source
    # Short reference -> absolute URL, e.g. {"L3": "https://shop.com/products/red-hoodie"}.
    # Links appear in `text` as [link text](L3). The LLM answers with the reference and we
    # swap the real URL back in, so it can never invent a link that isn't on the page.
    links: dict[str, str] = field(default_factory=dict)


def _collect_json_ld(soup: BeautifulSoup) -> str:
    blocks: list[str] = []
    for tag in soup.find_all("script", attrs={"type": "application/ld+json"}):
        raw = tag.string or tag.get_text()
        try:
            blocks.append(json.dumps(json.loads(raw), ensure_ascii=False, separators=(",", ":")))
        except (json.JSONDecodeError, TypeError):
            continue
    return "\n".join(blocks)[:MAX_JSON_LD_CHARS]


def _absolute(href: str, base_url: str) -> str | None:
    href = href.strip()
    if not href or href.startswith("#"):
        return None
    url, _ = urldefrag(urljoin(base_url, href))
    if urlparse(url).scheme not in ("http", "https") or len(url) > MAX_URL_CHARS:
        return None  # javascript:, mailto:, tel:, data: ...
    return url


def _mark_links(soup: BeautifulSoup, base_url: str) -> dict[str, str]:
    """Rewrite <a href> tags in place as '[text](Ln)' and return the reference table."""
    refs: dict[str, str] = {}
    by_url: dict[str, str] = {}
    for a in soup.find_all("a", href=True):
        url = _absolute(a["href"], base_url)
        label = a.get_text(" ", strip=True)
        if not label:
            img = a.find("img", alt=True)
            label = img["alt"].strip() if img else ""
        if url is None or not label:
            continue
        if url in by_url:  # product cards often link the image and the title to the same page
            continue
        if len(refs) >= MAX_LINKS:
            break
        ref = f"L{len(refs) + 1}"
        refs[ref] = url
        by_url[url] = ref
        a.replace_with(f" [{label}]({ref}) ")
    return refs


def clean_html(html: str, base_url: str | None = None) -> CleanPage:
    """Pass base_url to keep links (as [text](Ln) references); leave it out for text only."""
    soup = BeautifulSoup(html, "lxml")
    json_ld = _collect_json_ld(soup)
    title = soup.title.get_text(" ", strip=True) if soup.title else ""
    meta = soup.find("meta", attrs={"name": "description"})
    description = meta.get("content", "").strip() if meta else ""

    for tag in soup(DROP_TAGS):
        tag.decompose()
    links = _mark_links(soup, base_url) if base_url else {}
    body = soup.body or soup
    text = body.get_text("\n", strip=True)
    text = re.sub(r"[ \t\u00a0]+", " ", text)
    text = re.sub(r"\n{2,}", "\n", text)
    if description and description not in text:
        text = f"{description}\n{text}"
    return CleanPage(title=title, text=text.strip(), json_ld=json_ld, links=links)


def visible_text_length(html: str) -> int:
    return len(clean_html(html).text)
