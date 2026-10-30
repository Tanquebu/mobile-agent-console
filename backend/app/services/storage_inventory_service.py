"""Fotografia host dello spazio: sola lettura, senza accesso ai progetti."""
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, HttpUrl, field_validator


class StorageProject(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=128)
    bytes: int = Field(ge=0, le=2**63-1)
    dependency_bytes: int = Field(ge=0, le=2**63-1)
    activity: Literal["active_evidence", "needs_review"]
    last_commit: str | None = Field(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$")


class StorageJob(BaseModel):
    model_config = ConfigDict(extra="forbid")
    label: str = Field(min_length=1, max_length=128)
    state: Literal["ok", "running", "error", "unknown"]
    collected_at: datetime | None = None
    eligible_bytes: int = Field(default=0, ge=0, le=2**63-1)
    removed_bytes: int = Field(default=0, ge=0, le=2**63-1)
    error_count: int = Field(default=0, ge=0, le=100000)
    url: HttpUrl | None = None

    @field_validator("url")
    @classmethod
    def no_credentials(cls, value: HttpUrl | None) -> HttpUrl | None:
        if value and (value.username or value.password):
            raise ValueError("Credentials not permitted")
        return value


class StorageInventoryState(BaseModel):
    model_config = ConfigDict(extra="forbid")
    schema_version: Literal[1]
    collected_at: datetime
    total_bytes: int = Field(ge=1, le=2**63-1)
    free_bytes: int = Field(ge=0, le=2**63-1)
    free_change_bytes: int | None = Field(default=None, ge=-(2**63), le=2**63-1)
    projects: list[StorageProject] = Field(max_length=500)
    jobs: list[StorageJob] = Field(default_factory=list, max_length=32)
    stale: bool = False


class StorageInventoryService:
    def __init__(self, path: Path, max_age_seconds: int = 172800) -> None:
        self.path = path
        self.max_age_seconds = max_age_seconds

    def read(self, now: datetime | None = None) -> StorageInventoryState | None:
        try:
            with self.path.open("rb") as handle:
                data = handle.read(1048577)
            if len(data) > 1048576:
                return None
            state = StorageInventoryState.model_validate_json(data)
        except (OSError, ValueError):
            return None
        collected = state.collected_at
        if collected.tzinfo is None:
            collected = collected.replace(tzinfo=UTC)
        age = ((now or datetime.now(UTC)) - collected).total_seconds()
        if age < -300 or state.free_bytes > state.total_bytes:
            return None
        state.stale = age > self.max_age_seconds
        return state
