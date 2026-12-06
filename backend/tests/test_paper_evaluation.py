import csv
import importlib.util
import json
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "build_paper_evaluation.py"
spec = importlib.util.spec_from_file_location("build_paper_evaluation", SCRIPT)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


def _sheet(path, rows, header):
    with path.open("w", newline="", encoding="utf-8-sig") as handle:
        writer = csv.writer(handle)
        writer.writerow(header)
        writer.writerows(rows)


def test_kappa_matches_hand_calculation():
    assert module._kappa(["a", "a", "b", "b"], ["a", "a", "b", "b"]) == 1.0
    # observed 0.5, expected 0.5 -> 0
    assert module._kappa(["a", "a", "b", "b"], ["a", "b", "a", "b"]) == 0.0
    assert module._kappa(["", ""], ["a", "b"]) is None


def test_score_compares_human_labels_with_hidden_ai_key(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(module, "OUT", tmp_path)
    _sheet(tmp_path / "claim_review_key.csv",
           [["C001", "c1", "e1", "v4", "result", "yes", "supported", "", "valid", "valid"],
            ["C002", "c2", "e2", "v4", "limitation", "yes", "supported", "", "valid", "valid"],
            ["C003", "c3", "e3", "v3", "other", "no (V3 transport default)", "contradicted", "", "valid", "valid"]],
           ["review_id", "claim_id", "claim_evidence_id", "extraction_contract", "recorded_type", "type_reliable",
            "ai_assessment", "ai_rationale", "literal_check", "source_location_check"])
    header = ["review_id", "R_quote_on_page (yes|no)", "R_support (...)", "R_type (...)"]
    _sheet(tmp_path / "a.csv", [["C001", "yes", "supported", "result"], ["C002", "yes", "not_supported", "result"],
                                ["C003", "no", "contradicted", ""]], header)
    _sheet(tmp_path / "b.csv", [["C001", "yes", "supported", ""], ["C002", "yes", "not_supported", ""], ["C003", "", "", ""]], header)
    module.score(tmp_path / "a.csv", tmp_path / "b.csv")
    result = json.loads(capsys.readouterr().out)
    assert result["reviewed_rows"] == 3
    assert result["unsupported_claim_rate_(not_supported+contradicted)"] == "2/3 (66.7%)"
    assert result["ai_judge_exact_agreement"] == "2/3 (66.7%)"
    assert result["precision_of_ai_supported"] == "1/2 (50.0%)"
    assert result["recorded_type_accuracy_(V4 only)"] == "1/2 (50.0%)"  # the V3 row is excluded
    assert result["quote_found_on_cited_page"] == "2/3 (66.7%)"
    assert result["inter_rater_rows"] == 2


def test_score_rejects_unknown_labels(tmp_path, monkeypatch):
    monkeypatch.setattr(module, "OUT", tmp_path)
    _sheet(tmp_path / "claim_review_key.csv", [["C001", "supported", "yes", "result"]],
           ["review_id", "ai_assessment", "type_reliable", "recorded_type"])
    _sheet(tmp_path / "a.csv", [["C001", "maybe"]], ["review_id", "R_support"])
    try:
        module.score(tmp_path / "a.csv", None)
    except SystemExit as error:
        assert "C001" in str(error)
    else:
        raise AssertionError("invalid label accepted")


def test_snapshot_reads_source_without_writing(tmp_path, monkeypatch):
    import sqlite3
    source = tmp_path / "source.db"
    db = sqlite3.connect(source)
    db.execute("create table t (x)")
    db.execute("insert into t values (1)")
    db.commit()
    db.close()
    before = source.read_bytes()
    monkeypatch.setattr(module, "SNAPSHOT", tmp_path / "copy.db")
    copy = module.snapshot(source)
    assert source.read_bytes() == before
    assert sqlite3.connect(copy).execute("select x from t").fetchall() == [(1,)]
