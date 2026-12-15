"""A heartbeat for background jobs, so the admin board can say when one has stopped.

One row per job (today only the payment sweep) holding when its last round finished and, if that round went
wrong, the kind of error (never its message). Every round overwrites it. The board reads it: no row means the job
never ran, an old row means it has gone quiet.

Revision ID: 0016
Revises: 0015
"""
import sqlalchemy as sa
from alembic import op

revision = '0016'
down_revision = '0015'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        'job_heartbeats',
        sa.Column('name', sa.Text, primary_key=True),
        sa.Column('last_run_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('last_error', sa.Text),
        sa.CheckConstraint("name IN ('payment_sweep')", name='ck_job_heartbeats_name'),
        sa.CheckConstraint("last_error IS NULL OR last_error ~ '^[A-Za-z][A-Za-z0-9_]{0,63}$'",
                           name='ck_job_heartbeats_error_kind'),
    )


def downgrade():
    op.drop_table('job_heartbeats')
