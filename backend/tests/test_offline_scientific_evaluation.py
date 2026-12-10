from app.services.offline_scientific_evaluation import (
    DEVELOPMENT,
    HELD_OUT,
    OBSERVATIONAL,
    aggregate_gap_missing_flags,
    evaluation_subset,
    frozen_sample,
    gap_missing_evidence_flags,
    gap_case_id,
    metric,
    novelty_case_id,
    novelty_metric_ledger,
    sampling_counts,
    validate_gap_packet,
    validate_novelty_packet,
)


def test_subset_never_promotes_unlabelled_or_development_records_to_held_out():
    assert evaluation_subset("development-doc", {"development-doc"}, {"held-doc"}) == DEVELOPMENT
    assert evaluation_subset("held-doc", {"development-doc"}, {"held-doc"}) == HELD_OUT
    assert evaluation_subset("historical-doc", {"development-doc"}, {"held-doc"}) == OBSERVATIONAL


def test_frozen_sample_is_stable_bounded_and_retains_flagged_negative():
    rows = [
        {"case_id": "a", "job_id": "job-1"}, {"case_id": "b", "job_id": "job-1"},
        {"case_id": "c", "job_id": "job-1", "flagged": True}, {"case_id": "d", "job_id": "job-2"},
    ]
    first = frozen_sample(rows, per_job_limit=1)
    second = frozen_sample(reversed(rows), per_job_limit=1)
    assert [row["case_id"] for row in first] == [row["case_id"] for row in second]
    assert "c" in {row["case_id"] for row in first}
    assert len([row for row in first if row["job_id"] == "job-1"]) == 2
    counts = sampling_counts(rows, first)
    assert counts == {"eligible_total": 4, "eligible_flagged": 1, "eligible_ordinary": 3,
                      "selected_total": 3, "selected_flagged": 1, "selected_ordinary": 2}


def test_frozen_sample_only_flagged_cases_are_retained_in_addition_to_empty_quota():
    rows = [{"case_id": "a", "job_id": "job-1", "flagged": True},
            {"case_id": "b", "job_id": "job-1", "flagged": True}]
    selected = frozen_sample(rows, per_job_limit=1)
    assert {row["case_id"] for row in selected} == {"a", "b"}
    assert sampling_counts(rows, selected)["selected_ordinary"] == 0


def test_frozen_sample_without_flagged_cases_obeys_each_job_quota():
    rows = [{"case_id": f"a{index}", "job_id": "job-1"} for index in range(3)] + [
        {"case_id": "b0", "job_id": "job-2"}]
    selected = frozen_sample(rows, per_job_limit=1)
    assert len(selected) == 2
    assert {row["job_id"] for row in selected} == {"job-1", "job-2"}


def test_multiple_flagged_cases_do_not_reduce_ordinary_quota_or_duplicate_ids():
    rows = [{"case_id": "ordinary", "job_id": "job-1"},
            {"case_id": "negative-1", "job_id": "job-1", "flagged": True},
            {"case_id": "negative-2", "job_id": "job-1", "flagged": True}]
    selected = frozen_sample(rows, per_job_limit=1)
    assert {row["case_id"] for row in selected} == {"ordinary", "negative-1", "negative-2"}
    assert len({row["case_id"] for row in selected}) == len(selected)


def test_duplicate_case_ids_and_partial_metrics_are_rejected():
    try:
        frozen_sample([{"case_id": "same", "job_id": "one"}, {"case_id": "same", "job_id": "two"}])
    except ValueError as error:
        assert "unique" in str(error)
    else:
        raise AssertionError("duplicate case id accepted")
    try:
        metric("invalid", 1, None, label_source="x", subset="x")
    except ValueError as error:
        assert "both" in str(error)
    else:
        raise AssertionError("partial metric accepted")


def test_missing_labels_are_reported_not_estimated():
    result = metric("semantic_support_precision", None, None, label_source="human labels absent", subset="sample")
    assert result["measured"] is False and result["value"] is None


def test_gap_packet_preserves_stable_id_and_explicitly_marks_missing_evidence():
    case = {"gap_case_id": gap_case_id("gap-1"), "gap_id": "gap-1", "references": [],
            "missing_evidence_flags": ["no_saved_references"]}
    validate_gap_packet([case])
    assert case["gap_case_id"] == "gap:gap-1"


def test_gap_packet_rejects_duplicates_and_silent_quote_mismatches():
    mismatch = {"gap_case_id": gap_case_id("gap-1"), "gap_id": "gap-1", "references": [
        {"quote_matches_chunk": False, "missing_evidence_flags": []}], "missing_evidence_flags": []}
    try:
        validate_gap_packet([mismatch])
    except ValueError as error:
        assert "quotation mismatch" in str(error)
    else:
        raise AssertionError("silent quotation mismatch accepted")
    valid = {"gap_case_id": gap_case_id("gap-1"), "gap_id": "gap-1", "references": [],
             "missing_evidence_flags": ["no_saved_references"]}
    duplicate = {**valid}
    try:
        validate_gap_packet([valid, duplicate])
    except ValueError as error:
        assert "unique" in str(error)
    else:
        raise AssertionError("duplicate gap case accepted")


def test_gap_flags_no_novelty_and_missing_comparability_are_explicit():
    assert gap_missing_evidence_flags(recorded_comparability=None, novelty_challenges=[]) == [
        "novelty_not_evaluated", "comparability_not_recorded"]


def test_completed_no_clear_match_is_not_reported_as_missing_novelty_evaluation():
    flags = gap_missing_evidence_flags(recorded_comparability={"version": "comparability-v2"},
                                       novelty_challenges=[{"search_status": "completed", "challenge_outcome": "no_clear_match"}])
    assert flags == []


def test_gap_flags_distinguish_legacy_and_current_comparability():
    assert gap_missing_evidence_flags(recorded_comparability={"version": "comparability-v1"}, novelty_challenges=[{}]) == [
        "legacy_comparability_only"]
    assert gap_missing_evidence_flags(recorded_comparability={"version": "comparability-v2"}, novelty_challenges=[{}]) == []


def test_gap_missing_flag_summary_is_deterministic_and_counts_case_and_reference_flags():
    cases = [
        {"gap_case_id": "gap:b", "missing_evidence_flags": ["novelty_not_evaluated"],
         "supporting_evidence": [{"missing_evidence_flags": ["quotation_mismatch"]}]},
        {"gap_case_id": "gap:a", "missing_evidence_flags": ["comparability_not_recorded", "novelty_not_evaluated"],
         "supporting_evidence": []},
    ]
    expected = {"comparability_not_recorded": 1, "novelty_not_evaluated": 2, "quotation_mismatch": 1}
    assert aggregate_gap_missing_flags(cases) == expected
    assert aggregate_gap_missing_flags(reversed(cases)) == expected


def test_novelty_packet_preserves_candidate_identity_and_parent_gap():
    case = {"novelty_case_id": novelty_case_id("candidate-1"), "candidate_id": "candidate-1",
            "parent_gap_id": "gap-1", "research_topic": "Citation faithfulness", "proposed_gap_statement": "Test citations",
            "reviewer_labels": {}}
    validate_novelty_packet([case])
    assert case["novelty_case_id"] == "novelty:candidate-1"


def test_novelty_packet_rejects_duplicate_or_missing_parent_provenance():
    case = {"novelty_case_id": novelty_case_id("candidate-1"), "candidate_id": "candidate-1",
            "parent_gap_id": "gap-1", "research_topic": "topic", "proposed_gap_statement": "gap", "reviewer_labels": {}}
    try:
        validate_novelty_packet([case, {**case}])
    except ValueError as error:
        assert "unique" in str(error)
    else:
        raise AssertionError("duplicate novelty candidate accepted")
    try:
        validate_novelty_packet([{**case, "parent_gap_id": ""}])
    except ValueError as error:
        assert "parent-gap" in str(error)
    else:
        raise AssertionError("missing parent gap accepted")


def test_novelty_metrics_stay_unmeasured_without_reviewer_labels_and_count_metadata():
    cases = [{"candidate_id": "a", "system_screening_outcome": "addressed", "missing_metadata_flags": ["abstract_missing"],
              "reviewer_labels": {}},
             {"candidate_id": "b", "system_screening_outcome": "no_clear_match", "missing_metadata_flags": [],
              "reviewer_labels": {}}]
    ledger = {item["name"]: item for item in novelty_metric_ledger(cases)}
    assert ledger["relevant_candidate_precision"]["measured"] is False
    assert ledger["false_positive_rate_among_predicted_addressed"]["measured"] is False
    assert ledger["gap_coverage_labelled_fraction"]["measured"] is False
    assert ledger["missing_metadata_rate"]["numerator"] == 1 and ledger["missing_metadata_rate"]["denominator"] == 2
