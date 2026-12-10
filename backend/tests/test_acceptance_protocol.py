import pytest

from app.services.acceptance_protocol import (
    DEFAULT_CONTROL,
    EXTENDED_ANALYSIS,
    STRESS_ACCEPTANCE,
    validate_fresh_topics,
    validate_modes,
)


def test_frozen_acceptance_modes_obey_existing_server_budget_rules():
    assert validate_modes() == (DEFAULT_CONTROL, EXTENDED_ANALYSIS, STRESS_ACCEPTANCE)
    assert (DEFAULT_CONTROL.analysis_papers, DEFAULT_CONTROL.gap_requests, DEFAULT_CONTROL.cloud_requests,
            DEFAULT_CONTROL.cloud_output_tokens) == (3, 1, 8, 4096)
    assert (EXTENDED_ANALYSIS.analysis_papers, EXTENDED_ANALYSIS.gap_requests, EXTENDED_ANALYSIS.cloud_requests,
            EXTENDED_ANALYSIS.cloud_output_tokens) == (5, 3, 13, 6656)
    assert (STRESS_ACCEPTANCE.analysis_papers, STRESS_ACCEPTANCE.gap_requests, STRESS_ACCEPTANCE.cloud_requests,
            STRESS_ACCEPTANCE.cloud_output_tokens) == (8, 5, 21, 10752)


def test_acceptance_topics_must_be_three_distinct_and_not_historical():
    topics = ["Wastewater surveillance for influenza admission forecasting",
              "Fairness of automated essay scoring for multilingual secondary-school students",
              "Secure Python code generation benchmark evaluation"]
    validate_fresh_topics(topics, {"Graph neural networks for fake news detection"})
    with pytest.raises(ValueError, match="distinct"):
        validate_fresh_topics(topics[:2] + [topics[0]], set())
    with pytest.raises(ValueError, match="overlap"):
        validate_fresh_topics(topics, {topics[1]})
