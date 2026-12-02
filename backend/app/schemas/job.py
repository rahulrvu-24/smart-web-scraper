import uuid
from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.extraction.fields import FieldSet, FieldSpec
from app.models import JobStatus


class JobCreate(BaseModel):
    url: str = Field(min_length=1, max_length=2048)
    schema_id: uuid.UUID | None = None
    fields: dict[str, FieldSpec] | None = None
    render_js: bool = False

    @field_validator("fields")
    @classmethod
    def _valid_fields(cls, value: dict[str, FieldSpec] | None) -> dict[str, FieldSpec] | None:
        # No fields at all means "extract everything".
        return None if not value else FieldSet(fields=value).fields

    @model_validator(mode="after")
    def _schema_or_fields(self) -> "JobCreate":
        if self.schema_id is not None and self.fields is not None:
            raise ValueError("Send either schema_id or fields, not both")
        return self


class ResultRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    data: dict[str, Any]
    is_valid: bool
    validation_errors: list[Any] | None
    llm_model: str | None
    final_url: str | None
    page_title: str | None
    fetch_method: str | None
    input_tokens: int
    output_tokens: int
    latency_ms: int | None
    created_at: datetime


class JobSummary(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    url: str
    kind: str
    query: str | None
    status: JobStatus
    schema_id: uuid.UUID | None
    render_js: bool
    attempts: int
    error_message: str | None
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None


class JobRead(JobSummary):
    fields: dict[str, FieldSpec]
    result: ResultRead | None


class JobPage(BaseModel):
    items: list[JobSummary]
    total: int


class CompareCreate(BaseModel):
    query: str = Field(min_length=2, max_length=200)
    # Which shops to search (keys from GET /compare/sources). Empty = every available shop.
    sources: list[str] = Field(default_factory=list, max_length=20)

    @field_validator("query")
    @classmethod
    def _clean_query(cls, value: str) -> str:
        value = " ".join(value.split())
        if len(value) < 2:
            raise ValueError("Type at least two characters")
        return value


class CompareSource(BaseModel):
    key: str
    name: str
    kind: str
    available: bool
    note: str | None = None
