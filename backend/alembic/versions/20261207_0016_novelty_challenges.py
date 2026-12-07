"""Persist bounded novelty-challenge screening without changing gap decisions."""
from alembic import op
import sqlalchemy as sa

revision = "20261207_0016"
down_revision = "20261126_0015"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table("novelty_challenges",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("gap_id", sa.String(36), sa.ForeignKey("automated_provisional_gaps.id", ondelete="CASCADE"), nullable=False),
        sa.Column("challenge_version", sa.String(64), nullable=False),
        sa.Column("search_status", sa.String(32), nullable=False), sa.Column("outcome", sa.String(32), nullable=False),
        sa.Column("queries", sa.JSON(), nullable=False), sa.Column("limitation", sa.Text(), nullable=False),
        sa.Column("error_code", sa.String(64)), sa.Column("searched_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("gap_id", "challenge_version", name="uq_novelty_challenge_gap_version"))
    op.create_index("ix_novelty_challenges_gap_id", "novelty_challenges", ["gap_id"])
    op.create_table("novelty_challenge_candidates",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("challenge_id", sa.String(36), sa.ForeignKey("novelty_challenges.id", ondelete="CASCADE"), nullable=False),
        sa.Column("identity_key", sa.String(640), nullable=False), sa.Column("title", sa.Text(), nullable=False),
        sa.Column("doi", sa.String(512)), sa.Column("arxiv_id", sa.String(128)), sa.Column("openalex_id", sa.String(512)),
        sa.Column("publication_year", sa.Integer()), sa.Column("source_url", sa.Text()), sa.Column("matched_concepts", sa.JSON(), nullable=False),
        sa.Column("evidence_kind", sa.String(32), nullable=False), sa.Column("screening_reason", sa.Text(), nullable=False),
        sa.Column("evidence_limitations", sa.Text(), nullable=False), sa.Column("outcome", sa.String(32), nullable=False),
        sa.Column("published_after_sources", sa.Boolean()),
        sa.UniqueConstraint("challenge_id", "identity_key", name="uq_novelty_challenge_candidate_identity"))


def downgrade():
    op.drop_table("novelty_challenge_candidates")
    op.drop_index("ix_novelty_challenges_gap_id", table_name="novelty_challenges")
    op.drop_table("novelty_challenges")
