"""Gap-only script: runs Agent 2 once, refuses without consent or budget, never retries, calls nothing else."""
import importlib.util
from pathlib import Path

import pytest
from sqlalchemy import func, select

from app.db.base import Base
from app.db.session import create_session_factory, create_sqlite_engine
from app.models.research import AutomatedProvisionalGap, ModelRun
from app.schemas.research import AgentRole, ClaimType, ModelRunStatus
from app.services.cloud_inference import CloudInferenceError
from app.services.ollama_client import InferenceMetrics
from test_gap_rules import ProvisionalGapResponse, build

SPEC = importlib.util.spec_from_file_location("run_gap_stage", Path(__file__).resolve().parents[1] / "scripts" / "run_gap_stage.py")
script = importlib.util.module_from_spec(SPEC); SPEC.loader.exec_module(script)
L, R, F = ClaimType.LIMITATION, ClaimType.RESULT, ClaimType.FUTURE_DIRECTION


@pytest.fixture
def db(tmp_path, monkeypatch):
    engine = create_sqlite_engine("sqlite:///" + (tmp_path / "gap_stage.db").as_posix())
    Base.metadata.create_all(engine)
    factory = create_session_factory(engine)
    with factory() as session:
        job, records = build(session, monkeypatch, "rag", [L, R, F])
        job_id = job.id
        ids = [evidence.id for _, evidence, _ in records]
        pair = [records[0][0].paper_id, records[1][0].paper_id]
    # The command wrapper is tested independently of the deterministic
    # comparability classifier (covered in test_gap_rules).
    def comparable(_session, _job_id, packet):
        papers = [paper_id for paper_id in pair if any(item["paper_id"] == paper_id for item in packet.supporting)]
        return {"passed": True, "threshold": 2,
                "pairs": [{"papers": papers[:2], "classification": "comparable_same_question",
                           "comparable": True, "score": 2}], "comparable_papers": papers[:2]}
    monkeypatch.setattr("app.services.automated_provisional_gaps._comparability_verdict", comparable)
    yield factory, job_id, ids
    engine.dispose()


class Runner:
    def __init__(self, supporting=None, error=None):
        self.supporting, self.error, self.roles = supporting, error, []

    def generate(self, role, prompt, schema):
        self.roles.append(role)
        if self.error:
            raise self.error
        return ProvisionalGapResponse(statement="A bounded comparison remains open.", rationale="The findings differ.",
                                      uncertainty="Three papers cannot establish novelty.", supporting_evidence_ids=self.supporting), InferenceMetrics(0.1, 20, None)


def invoke(factory, job_id, runner, *flags):
    lines, budgets = [], []
    def runner_factory(max_requests, max_tokens):
        budgets.append((max_requests, max_tokens))
        return runner
    code = script.main([job_id, *flags], session_factory=factory, runner_factory=runner_factory, out=lines.append)
    return code, lines, budgets


def counts(factory, job_id):
    with factory() as s:
        roles = dict(s.execute(select(ModelRun.agent_role, func.count()).where(ModelRun.research_job_id == job_id).group_by(ModelRun.agent_role)).all())
        return roles, s.scalar(select(func.count(AutomatedProvisionalGap.id)).where(AutomatedProvisionalGap.research_job_id == job_id))


def test_runs_agent2_once_and_nothing_else(db):
    factory, job_id, ids = db
    before, _ = counts(factory, job_id)
    runner = Runner(supporting=[ids[0], ids[1]])  # limitation + result: anchored
    code, lines, budgets = invoke(factory, job_id, runner, "--consent")
    after, gaps = counts(factory, job_id)
    assert code == 0 and "Gap stage outcome: generated" in lines and gaps == 1
    assert any(line.startswith("Planned requests: 1 (at most 1).") for line in lines)
    assert runner.roles == [AgentRole.GAP_DETECTION] and budgets == [(1, 512)]
    assert after[AgentRole.GAP_DETECTION] == before.get(AgentRole.GAP_DETECTION, 0) + 1
    assert after[AgentRole.CLAIM_EXTRACTION] == before[AgentRole.CLAIM_EXTRACTION] and after[AgentRole.SEMANTIC_REVIEW] == before[AgentRole.SEMANTIC_REVIEW]
    # A second invocation reuses the recorded attempt; no new request.
    code, lines, _ = invoke(factory, job_id, runner, "--consent")
    after_reuse, gaps_after_reuse = counts(factory, job_id)
    assert code == 0 and "Gap stage outcome: reused" in lines and len(runner.roles) == 1
    assert after_reuse == after and gaps_after_reuse == gaps


def test_refuses_without_consent(db):
    factory, job_id, _ = db
    runner = Runner(supporting=[])
    code, lines, budgets = invoke(factory, job_id, runner)
    assert code == 2 and lines == ["Refused: --consent is required before any cloud request."] and budgets == [] and runner.roles == []


def test_refuses_when_the_job_has_no_budget_left(db):
    factory, job_id, _ = db
    with factory() as s:
        for _ in range(8):
            s.add(ModelRun(research_job_id=job_id, agent_role=AgentRole.CLAIM_EXTRACTION, model_tag="gemini-3.5-flash-lite",
                           model_config={"provider": "gemini", "output_tokens": 512}, prompt_template_version="claim-extraction-v4",
                           status=ModelRunStatus.SUCCESS))
        s.commit()
    runner = Runner(supporting=[])
    code, lines, budgets = invoke(factory, job_id, runner, "--consent")
    assert code == 3 and lines[0].startswith("Refused: remaining budget is 0 requests") and budgets == [] and runner.roles == []


def test_a_provider_failure_is_recorded_once_and_never_retried(db):
    factory, job_id, _ = db
    runner = Runner(error=CloudInferenceError("provider unavailable"))
    code, lines, _ = invoke(factory, job_id, runner, "--consent")
    assert code == 1 and "Gap stage outcome: failed" in lines and runner.roles == [AgentRole.GAP_DETECTION]
    with factory() as s:
        run = s.scalars(select(ModelRun).where(ModelRun.research_job_id == job_id, ModelRun.agent_role == AgentRole.GAP_DETECTION)).one()
        assert run.status == ModelRunStatus.FAILED
    code, lines, _ = invoke(factory, job_id, runner, "--consent")
    assert "Gap stage outcome: already_attempted" in lines and len(runner.roles) == 1  # no retry
