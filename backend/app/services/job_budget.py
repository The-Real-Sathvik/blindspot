"""A job's remaining shared cloud budget (8 requests, 4096 output tokens), as the run endpoint enforces it."""
from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.research import ModelRun

MAX_REQUESTS = 8
MAX_OUTPUT_TOKENS = 4096
MIN_OUTPUT_TOKENS_PER_REQUEST = 512


def remaining_cloud_budget(session: Session, job_id: str, *, max_requests: int = MAX_REQUESTS,
                           max_output_tokens: int = MAX_OUTPUT_TOKENS) -> tuple[int, int]:
    """(requests_remaining, output_tokens_remaining) after the job's recorded cloud runs.

    Local records (for example the comparability gate) and runs that never
    reached a provider are not counted, exactly as before.
    """
    cloud_runs = []
    for previous in session.scalars(select(ModelRun).where(ModelRun.research_job_id == job_id)).all():
        config = previous.model_config if isinstance(previous.model_config, dict) else {}
        if config.get("provider") not in {"gemini", "groq", "openrouter"}:
            continue
        if previous.error_category in {"CloudInputLimitError", "CloudConfigurationError"}:
            continue
        if previous.error_category == "CloudQuotaError" and not config.get("http_diagnostics"):
            continue
        cloud_runs.append(previous)
    output_tokens_reserved = sum(
        run.model_config.get("output_tokens", 0)
        for run in cloud_runs
        if isinstance(run.model_config, dict)
        and type(run.model_config.get("output_tokens", 0)) is int
        and run.model_config.get("output_tokens", 0) > 0
    )
    return max_requests - len(cloud_runs), max_output_tokens - output_tokens_reserved
