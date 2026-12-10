"""Retain source metadata used by future novelty-screening decisions.

Historical candidates remain null rather than being reconstructed from later
metadata, so their original evidence limitation stays visible.
"""
from alembic import op
import sqlalchemy as sa


revision = "20261208_0017"
down_revision = "20261207_0016"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("novelty_challenge_candidates", sa.Column("screening_evidence", sa.JSON(), nullable=True))
    op.add_column("novelty_challenge_candidates", sa.Column("screening_evidence_version", sa.String(64), nullable=True))


def downgrade():
    op.drop_column("novelty_challenge_candidates", "screening_evidence_version")
    op.drop_column("novelty_challenge_candidates", "screening_evidence")
