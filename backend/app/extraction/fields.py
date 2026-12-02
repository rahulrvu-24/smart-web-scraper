"""The fields a user asks for, and the JSON Schema / Pydantic model built from them."""

import html
import re
from typing import Any, Literal
from urllib.parse import urlsplit

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    ValidationError,
    create_model,
    field_validator,
)

from app.scraper.html_clean import LINK_REF

FieldType = Literal["string", "number", "integer", "boolean", "string_list", "item_list"]
FIELD_NAME = re.compile(r"^[a-z][a-z0-9_]{0,49}$")
MAX_FIELDS = 25

# One thing found on a page: a product, an article, a link in a menu... with the page link to it.
ITEM_JSON_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "name": {"type": "string", "description": "What the item is called, as shown on the page"},
        "price": {"type": ["number", "null"], "description": "Price as a plain number, or null"},
        "url": {
            "type": ["string", "null"],
            "description": "The link reference for this item, like L12, copied from [text](L12). Null if it has no link.",
        },
        "section": {"type": ["string", "null"], "description": "The page section or heading it appears under"},
        "details": {"type": ["string", "null"], "description": "Short extra details, e.g. colour, size, rating"},
    },
    "required": ["name", "price", "url", "section", "details"],
    "additionalProperties": False,
}


class Item(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str
    price: float | None = None
    url: str | None = None
    section: str | None = None
    details: str | None = None


_JSON_TYPES: dict[str, dict[str, Any]] = {
    "string": {"type": ["string", "null"]},
    "number": {"type": ["number", "null"]},
    "integer": {"type": ["integer", "null"]},
    "boolean": {"type": ["boolean", "null"]},
    "string_list": {"type": ["array", "null"], "items": {"type": "string"}},
    "item_list": {"type": ["array", "null"], "items": ITEM_JSON_SCHEMA},
}
_PY_TYPES: dict[str, Any] = {
    "string": str | None,
    "number": float | None,
    "integer": int | None,
    "boolean": bool | None,
    "string_list": list[str] | None,
    "item_list": list[Item] | None,
}


class FieldSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    type: FieldType = "string"
    description: str = Field(default="", max_length=300)


class FieldSet(BaseModel):
    """Validated mapping of field name -> spec, e.g. {"price": {"type": "number"}}."""

    fields: dict[str, FieldSpec] = Field(min_length=1, max_length=MAX_FIELDS)

    @field_validator("fields")
    @classmethod
    def _names_are_identifiers(cls, value: dict[str, FieldSpec]) -> dict[str, FieldSpec]:
        for name in value:
            if not FIELD_NAME.match(name):
                raise ValueError(
                    f"Field name '{name}' must be lowercase letters, digits or _, starting with a letter"
                )
        return value


def to_json_schema(fields: dict[str, FieldSpec]) -> dict[str, Any]:
    """Strict JSON Schema: every key required, unknown keys forbidden, missing values = null."""
    properties = {}
    for name, spec in fields.items():
        prop = dict(_JSON_TYPES[spec.type])
        if spec.description:
            prop["description"] = spec.description
        properties[name] = prop
    return {
        "type": "object",
        "properties": properties,
        "required": list(fields),
        "additionalProperties": False,
    }


def validate_output(fields: dict[str, FieldSpec], data: Any) -> tuple[dict[str, Any], list[str]]:
    """Check the LLM's output against the fields. Returns (clean_data, errors)."""
    model = create_model(  # type: ignore[call-overload]
        "Extraction",
        __config__=ConfigDict(extra="forbid"),
        **{name: (_PY_TYPES[spec.type], ...) for name, spec in fields.items()},
    )
    if not isinstance(data, dict):
        return {}, ["Model output is not a JSON object"]
    try:
        return model.model_validate(data).model_dump(), []
    except ValidationError as exc:
        errors = [f"{'.'.join(str(p) for p in e['loc']) or 'output'}: {e['msg']}" for e in exc.errors()]
        cleaned = {name: data.get(name) for name in fields}
        return cleaned, errors


# "Extract everything": used when the user doesn't choose any fields.
AUTO_FIELDS: dict[str, FieldSpec] = {
    "page_title": FieldSpec(type="string", description="The page's main heading or title"),
    "page_type": FieldSpec(
        type="string", description="What kind of page this is, e.g. product listing, product page, article, home page"
    ),
    "summary": FieldSpec(type="string", description="Two or three sentences describing what the page offers"),
    "items": FieldSpec(
        type="item_list",
        description=(
            "Every distinct product, article, listing or useful link in the page content, in page order, "
            "each with its section heading and link reference. Skip navigation, login and cookie links."
        ),
    ),
}


def is_auto(fields: dict[str, Any]) -> bool:
    return not fields


def resolve_links(data: Any, links: dict[str, str], structured_data: str = "") -> tuple[Any, int]:
    """Swap link references (L12) for real URLs. Item URLs that aren't on the page become null.

    Returns the new data and how many made-up links were removed.
    """
    page_urls = set(links.values())
    dropped = 0

    def walk(value: Any, is_url: bool = False) -> Any:
        nonlocal dropped
        if isinstance(value, dict):
            return {k: walk(v, is_url=(k == "url")) for k, v in value.items()}
        if isinstance(value, list):
            return [walk(v) for v in value]
        if isinstance(value, str):
            ref = value.strip().strip("()[]")
            if LINK_REF.match(ref):
                if ref in links:
                    return links[ref]
                dropped += 1
                return None
            if is_url and value not in page_urls and value not in structured_data:
                dropped += 1
                return None
            if not is_url and "&" in value:
                return html.unescape(value)  # sites often encode ' as &#39; in their data
        return value

    return walk(data), dropped


SLUG_STOP_WORDS = {"men", "mens", "women", "womens", "product", "products", "the", "and", "with", "for", "html", "www"}


def _words(text: str) -> set[str]:
    return set(re.findall(r"[a-z0-9]+", text.lower().replace("'", "")))


def _slug_words(url: str) -> set[str]:
    path = urlsplit(url).path.rstrip("/")
    slug = path.rsplit("/", 1)[-1].rsplit(".", 1)[0]
    return {w for w in _words(slug.replace("_", "-")) if len(w) > 1 and w not in SLUG_STOP_WORDS}


def _slug_match(name: str, url: str) -> float:
    slug = _slug_words(url)
    return len(slug & _words(name)) / len(slug) if len(slug) >= 2 else 0.0


def realign_item_links(data: Any, links: dict[str, str]) -> tuple[Any, int]:
    """Fix items paired with the wrong link.

    On product grids the model sometimes pairs each name with the link that follows it
    (an off-by-one shift). Most product URLs contain the product's name, so when another
    link on the page matches an item's name clearly better than its current link, use that one.
    Returns the data and how many links were re-paired.
    """
    candidates = [u for u in dict.fromkeys(links.values()) if len(_slug_words(u)) >= 2]
    fixed = 0
    if not candidates:
        return data, 0

    def fix_items(items: list[Any]) -> None:
        nonlocal fixed
        for item in items:
            if not isinstance(item, dict) or not isinstance(item.get("name"), str):
                continue
            current = item.get("url")
            current_score = _slug_match(item["name"], current) if isinstance(current, str) else 0.0
            if current_score >= 0.75:
                continue
            best = max(candidates, key=lambda u: _slug_match(item["name"], u))
            best_score = _slug_match(item["name"], best)
            if best != current and best_score >= 0.6 and best_score >= current_score + 0.25:
                item["url"] = best
                fixed += 1

    if isinstance(data, dict):
        for value in data.values():
            if isinstance(value, list) and value and all(isinstance(v, dict) and "url" in v for v in value):
                fix_items(value)
    return data, fixed
