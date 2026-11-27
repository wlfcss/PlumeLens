"""Pydantic schemas for analysis endpoints."""

from __future__ import annotations

from typing import Literal, Self

from pydantic import BaseModel, Field, model_validator

RunDesiredState = Literal["running", "paused", "cancelled", "completed"]


class AnalysisBatchRequest(BaseModel):
    """Request body for POST /analysis/batch."""

    library_id: str = Field(..., description="Library to analyze")
    force_rerun: bool = Field(
        default=False,
        description="Ignore cache hits and rerun ONNX pipeline",
    )
    retry_stage_failures: bool = Field(
        default=False,
        description="Retry only photos with a retryable stage failure",
    )

    @model_validator(mode="after")
    def validate_rerun_mode(self) -> Self:
        if self.force_rerun and self.retry_stage_failures:
            raise ValueError("force_rerun and retry_stage_failures are mutually exclusive")
        return self


class AnalysisBatchResponse(BaseModel):
    """Response from POST /analysis/batch."""

    library_id: str
    enqueued: int
    stats: dict[str, int]


class QueueStats(BaseModel):
    """Queue statistics per library."""

    library_id: str | None = None
    stats: dict[str, int]  # {status: count}
    run_id: str | None = None
    desired_state: RunDesiredState | None = None


class TaskRow(BaseModel):
    """Projection of a task_queue row for UI."""

    id: str
    photo_id: str
    library_id: str
    status: str
    priority: int
    attempts: int
    error_message: str | None
    created_at: str
    started_at: str | None
    completed_at: str | None


class AnalysisProgressEvent(BaseModel):
    """SSE event payload for analysis progress."""

    library_id: str
    completed: int
    total: int
    pending: int
    processing: int
    failed: int
    dead: int
    current_photo_id: str | None = None
    run_id: str | None = None
    desired_state: RunDesiredState | None = None
