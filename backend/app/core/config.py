"""Configuration loaded from the project-root .env without exposing secrets."""
from dataclasses import dataclass, field
from pathlib import Path
import os

from dotenv import load_dotenv


PROJECT_ROOT = Path(__file__).resolve().parents[3]
ENV_FILE = PROJECT_ROOT / ".env"


class ConfigurationError(RuntimeError):
    """Raised when required local configuration is unavailable."""


@dataclass(frozen=True)
class OpenAlexSettings:
    api_key: str = field(repr=False)
    timeout_seconds: float = 15.0
    max_retries: int = 3
    requests_per_second: float = 25.0


@dataclass(frozen=True)
class CloudInferenceSettings:
    gemini_api_key: str = field(repr=False)
    groq_api_key: str = field(repr=False)
    openrouter_api_key: str | None = field(default=None, repr=False)
    free_tier_confirmed: bool = True


@dataclass(frozen=True)
class AutonomousAnalysisLimits:
    """Explicit, bounded autonomous-analysis capacity.

    Defaults preserve the existing eight-call free-tier plan. Larger analyses
    are opt-in because every paper needs extraction and assessment before its
    findings can influence Agent 2.
    """
    analysis_papers: int = 3
    recovery_attempts: int = 3
    cloud_requests: int = 8
    cloud_output_tokens: int = 4096
    gap_requests: int = 1

    def __post_init__(self) -> None:
        if not 1 <= self.analysis_papers <= 8:
            raise ConfigurationError("BLINDSPOT_AUTONOMOUS_ANALYSIS_PAPERS must be between 1 and 8.")
        if not 0 <= self.recovery_attempts <= 8:
            raise ConfigurationError("BLINDSPOT_AUTONOMOUS_RECOVERY_ATTEMPTS must be between 0 and 8.")
        if not 0 <= self.gap_requests <= 5:
            raise ConfigurationError("BLINDSPOT_AUTONOMOUS_GAP_REQUESTS must be between 0 and 5.")
        required_requests = (2 * self.analysis_papers) + self.gap_requests
        if not required_requests <= self.cloud_requests <= 21:
            raise ConfigurationError("BLINDSPOT_AUTONOMOUS_CLOUD_MAX_REQUESTS must cover the plan (maximum 21).")
        if not required_requests * 512 <= self.cloud_output_tokens <= 10752:
            raise ConfigurationError("BLINDSPOT_AUTONOMOUS_CLOUD_MAX_OUTPUT_TOKENS must reserve 512 per permitted request (maximum 10752).")


def _bounded_env_int(name: str, default: int) -> int:
    raw = os.getenv(name, "").strip()
    if not raw:
        return default
    try:
        return int(raw)
    except ValueError as error:
        raise ConfigurationError(f"{name} must be an integer.") from error


def load_autonomous_analysis_limits() -> AutonomousAnalysisLimits:
    """Load an opt-in deep-analysis plan; the eight-call plan remains default."""
    load_dotenv(dotenv_path=ENV_FILE, override=False)
    return AutonomousAnalysisLimits(
        analysis_papers=_bounded_env_int("BLINDSPOT_AUTONOMOUS_ANALYSIS_PAPERS", 3),
        recovery_attempts=_bounded_env_int("BLINDSPOT_AUTONOMOUS_RECOVERY_ATTEMPTS", 3),
        cloud_requests=_bounded_env_int("BLINDSPOT_AUTONOMOUS_CLOUD_MAX_REQUESTS", 8),
        cloud_output_tokens=_bounded_env_int("BLINDSPOT_AUTONOMOUS_CLOUD_MAX_OUTPUT_TOKENS", 4096),
        gap_requests=_bounded_env_int("BLINDSPOT_AUTONOMOUS_GAP_REQUESTS", 1),
    )


def load_openalex_settings() -> OpenAlexSettings:
    """Load the OpenAlex key from the project root without logging its value."""
    load_dotenv(dotenv_path=ENV_FILE, override=False)
    api_key = os.getenv("OPENALEX_API_KEY", "").strip()
    if not api_key:
        raise ConfigurationError("OPENALEX_API_KEY is required in the project-root .env file.")
    return OpenAlexSettings(api_key=api_key)


EVIDENCE_SELECTION_PAGE_ORDER = "page_order"
EVIDENCE_SELECTION_RANKED = "ranked"


def load_evidence_selection_mode() -> str:
    """Chunk order for autonomous claim extraction. Off (page order) unless explicitly enabled.

    BLINDSPOT_RANKED_EVIDENCE_SELECTION=true sends chunks in the offline
    evidence-retrieval ranking instead of page order.
    """
    load_dotenv(dotenv_path=ENV_FILE, override=False)
    enabled = os.getenv("BLINDSPOT_RANKED_EVIDENCE_SELECTION", "").strip().casefold() == "true"
    return EVIDENCE_SELECTION_RANKED if enabled else EVIDENCE_SELECTION_PAGE_ORDER


CLAIM_CONTRACT_V3 = "v3"
CLAIM_CONTRACT_V4 = "v4"


def load_claim_contract() -> str:
    """Claim/assessment contracts for autonomous runs: v3 (default) or v4 (typed multi-claim + batched assessment).

    BLINDSPOT_CLAIM_CONTRACT=v4 enables Claim Extraction V4 and batched
    assessment; anything else keeps the existing V3 extraction and V2 assessment.
    """
    load_dotenv(dotenv_path=ENV_FILE, override=False)
    value = os.getenv("BLINDSPOT_CLAIM_CONTRACT", "").strip().casefold()
    return CLAIM_CONTRACT_V4 if value == CLAIM_CONTRACT_V4 else CLAIM_CONTRACT_V3


def load_cloud_inference_settings() -> CloudInferenceSettings:
    """Load cloud keys only after a developer explicitly confirms free-tier use."""
    load_dotenv(dotenv_path=ENV_FILE, override=False)
    if os.getenv("BLINDSPOT_CLOUD_FREE_TIER_CONFIRMED", "").strip().casefold() != "true":
        raise ConfigurationError("BLINDSPOT_CLOUD_FREE_TIER_CONFIRMED=true is required before cloud inference.")
    gemini = os.getenv("GEMINI_API_KEY", "").strip()
    groq = os.getenv("GROQ_API_KEY", "").strip()
    openrouter = os.getenv("OPENROUTER_API_KEY", "").strip() or None
    if not gemini or not groq:
        raise ConfigurationError("GEMINI_API_KEY and GROQ_API_KEY are required in the project-root .env file.")
    return CloudInferenceSettings(gemini_api_key=gemini, groq_api_key=groq, openrouter_api_key=openrouter)
