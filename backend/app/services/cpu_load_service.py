from datetime import UTC, datetime
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field, model_validator


class CpuLoadState(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)

    schema_version: int = Field(ge=1, le=1)
    collected_at: datetime
    available: bool
    cpu_count: int | None = Field(ge=1, le=65536)
    used_percent: float | None = Field(ge=0, le=100)
    alert: bool

    @model_validator(mode="after")
    def coherent_measurement(self) -> "CpuLoadState":
        if self.collected_at.tzinfo is None:
            raise ValueError("timestamp must have timezone")
        if self.available and (self.cpu_count is None or self.used_percent is None):
            raise ValueError("missing CPU measurement")
        if not self.available and (self.alert or self.used_percent is not None):
            raise ValueError("unavailable CPU cannot report saturation")
        return self


class CpuLoadService:
    def __init__(self, path: str, max_age_seconds: int) -> None:
        self.path = Path(path).resolve()
        self.max_age_seconds = max_age_seconds

    def read(self, now: datetime | None = None) -> CpuLoadState | None:
        try:
            with self.path.open(encoding="utf-8") as stream:
                content = stream.read(8193)
            if len(content) > 8192:
                return None
            state = CpuLoadState.model_validate_json(content)
            age = ((now or datetime.now(UTC)) - state.collected_at).total_seconds()
            return state if -30 <= age <= self.max_age_seconds else None
        except (OSError, ValueError):
            return None
