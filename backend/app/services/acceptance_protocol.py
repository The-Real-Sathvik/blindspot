"""Pure validation for the frozen, offline Phase 5E acceptance protocol."""
from __future__ import annotations

from dataclasses import dataclass

from app.core.config import AutonomousAnalysisLimits, ConfigurationError


@dataclass(frozen=True)
class AcceptanceMode:
    name: str
    analysis_papers: int
    gap_requests: int
    cloud_requests: int
    cloud_output_tokens: int

    def limits(self) -> AutonomousAnalysisLimits:
        return AutonomousAnalysisLimits(analysis_papers=self.analysis_papers,
                                        recovery_attempts=self.analysis_papers,
                                        gap_requests=self.gap_requests,
                                        cloud_requests=self.cloud_requests,
                                        cloud_output_tokens=self.cloud_output_tokens)


DEFAULT_CONTROL = AcceptanceMode("default_control", 3, 1, 8, 4096)
EXTENDED_ANALYSIS = AcceptanceMode("extended_analysis", 5, 3, 13, 6656)
STRESS_ACCEPTANCE = AcceptanceMode("stress_acceptance", 8, 5, 21, 10752)


def validate_fresh_topics(topics: list[str], historical_topics: set[str]) -> None:
    normalized = [" ".join(topic.casefold().split()) for topic in topics]
    if len(normalized) != 3 or len(set(normalized)) != 3:
        raise ValueError("the acceptance protocol requires three distinct topics")
    prior = {" ".join(topic.casefold().split()) for topic in historical_topics}
    overlap = sorted(set(normalized) & prior)
    if overlap:
        raise ValueError("acceptance topics overlap saved historical topics: " + "; ".join(overlap))


def validate_modes() -> tuple[AcceptanceMode, ...]:
    modes = (DEFAULT_CONTROL, EXTENDED_ANALYSIS, STRESS_ACCEPTANCE)
    for mode in modes:
        mode.limits()
    if DEFAULT_CONTROL != AcceptanceMode("default_control", 3, 1, 8, 4096):
        raise ConfigurationError("default acceptance control must preserve product defaults")
    return modes
