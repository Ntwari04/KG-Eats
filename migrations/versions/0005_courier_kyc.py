"""Courier KYC: applications, documents and an audit trail.

couriers: one application per user. status is pending, approved, rejected or
suspended. Only approved couriers may see offers or claim orders.
courier_documents: opaque references to uploaded files (id, licence, selfie).
courier_events: who did what and when, with the reason for rejections and
suspensions.

Revision ID: 0005
Revises: 0004
"""
from alembic import op
import sqlalchemy as sa

revision = '0005'
down_revision = '0004'
branch_labels = None
depends_on = None

PHONE_FORMAT = r"^\+2507[2389][0-9]{7}$"


def upgrade():
    op.create_table(
        'couriers',
        sa.Column('user_id', sa.Text, sa.ForeignKey('users.id'), primary_key=True),
        sa.Column('full_name', sa.Text, nullable=False),
        sa.Column('vehicle', sa.Text, nullable=False),
        sa.Column('payout_phone', sa.Text, nullable=False),
        sa.Column('status', sa.Text, nullable=False),
        sa.Column('submitted_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('decided_at', sa.DateTime(timezone=True)),
        sa.Column('decided_by', sa.Text, sa.ForeignKey('users.id')),
        sa.Column('decision_reason', sa.Text),
        sa.CheckConstraint("vehicle IN ('motorbike','bicycle','on_foot')", name='ck_couriers_vehicle'),
        sa.CheckConstraint("status IN ('pending','approved','rejected','suspended')",
                           name='ck_couriers_status'),
        sa.CheckConstraint(f"payout_phone ~ '{PHONE_FORMAT}'", name='ck_couriers_payout_phone'),
        sa.CheckConstraint("length(btrim(full_name)) >= 2", name='ck_couriers_full_name'),
    )
    op.create_index('ix_couriers_status_submitted', 'couriers', ['status', 'submitted_at'])
    op.create_table(
        'courier_documents',
        sa.Column('courier_id', sa.Text, sa.ForeignKey('couriers.user_id'), nullable=False),
        sa.Column('kind', sa.Text, nullable=False),
        sa.Column('file_ref', sa.Text, nullable=False),
        sa.Column('uploaded_at', sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint('courier_id', 'kind'),
        sa.CheckConstraint("kind IN ('id','licence','selfie')", name='ck_courier_documents_kind'),
        sa.CheckConstraint("length(btrim(file_ref)) > 0", name='ck_courier_documents_file_ref'),
    )
    op.create_table(
        'courier_events',
        sa.Column('id', sa.BigInteger, sa.Identity(), primary_key=True),
        sa.Column('courier_id', sa.Text, sa.ForeignKey('couriers.user_id'), nullable=False),
        sa.Column('actor_id', sa.Text, sa.ForeignKey('users.id'), nullable=False),
        sa.Column('event', sa.Text, nullable=False),
        sa.Column('reason', sa.Text),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
    )


def downgrade():
    op.drop_table('courier_events')
    op.drop_table('courier_documents')
    op.drop_index('ix_couriers_status_submitted', table_name='couriers')
    op.drop_table('couriers')
