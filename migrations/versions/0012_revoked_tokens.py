"""Signing out ends the session: a list of session tokens that were revoked.

Every session token now carries its own id (jti). Signing out adds that id here, and authenticate
refuses it from then on, on every device that holds a copy. A row is only needed until the token
would have expired anyway, so revoking tidies away rows past their expiry.

Tokens issued before this change have no id and are refused: everyone signs in again once.

Revision ID: 0012
Revises: 0011
"""
import sqlalchemy as sa
from alembic import op

revision = '0012'
down_revision = '0011'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        'revoked_tokens',
        sa.Column('jti', sa.Text, primary_key=True),
        sa.Column('user_id', sa.Text, sa.ForeignKey('users.id'), nullable=False),
        sa.Column('revoked_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('expires_at', sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("jti ~ '^[0-9a-f]{32}$'", name='ck_revoked_tokens_jti'),
    )
    op.create_index('ix_revoked_tokens_expires_at', 'revoked_tokens', ['expires_at'])


def downgrade():
    op.drop_index('ix_revoked_tokens_expires_at', table_name='revoked_tokens')
    op.drop_table('revoked_tokens')
