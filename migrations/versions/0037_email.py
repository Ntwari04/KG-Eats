"""Email: a confirmed address, the confirmation code, and what has already been emailed.

users.email_verified_at is set only by entering a code sent to that address, and cleared when the address changes.
Only a confirmed address receives receipts or can be used to sign in.

Revision ID: 0037
Revises: 0036
"""
from alembic import op
import sqlalchemy as sa

revision = '0037'
down_revision = '0036'
branch_labels = None
depends_on = None


def upgrade():
    op.add_column('users', sa.Column('email_verified_at', sa.DateTime(timezone=True), nullable=True))
    op.create_index('uq_users_verified_email', 'users', [sa.text('lower(email)')], unique=True,
                    postgresql_where=sa.text('email_verified_at IS NOT NULL'))
    op.create_table(
        'email_codes',
        sa.Column('user_id', sa.Text, sa.ForeignKey('users.id'), primary_key=True),
        sa.Column('email', sa.Text, nullable=False),
        sa.Column('code_hash', sa.Text, nullable=False),
        sa.Column('expires_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('attempts', sa.Integer, nullable=False),
        sa.Column('window_start', sa.DateTime(timezone=True), nullable=False),
        sa.Column('sends', sa.Integer, nullable=False),
    )
    op.create_table(
        'email_sent',
        sa.Column('kind', sa.Text, primary_key=True),
        sa.Column('ref', sa.Text, primary_key=True),
        sa.Column('sent_at', sa.DateTime(timezone=True), nullable=False),
    )
    for table in ('email_codes', 'email_sent'):
        op.execute(f'ALTER TABLE {table} ENABLE ROW LEVEL SECURITY')


def downgrade():
    op.drop_table('email_sent')
    op.drop_table('email_codes')
    op.drop_index('uq_users_verified_email', table_name='users')
    op.drop_column('users', 'email_verified_at')
