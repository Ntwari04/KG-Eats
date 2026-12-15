"""Uploaded files: the photos a courier applicant sends (ID, licence, selfie).

Stored in the database, so they are backed up and rolled back with everything else and no
file server has to be chosen yet. Each row is one upload, never changed afterwards. A
courier_documents row points at it with the reference 'upload:<id>'.

The database itself refuses a file that is not labelled JPEG, PNG or WebP, that is empty,
or whose recorded size is not its real size. (The application also checks the bytes.)

Revision ID: 0010
Revises: 0009
"""
from alembic import op
import sqlalchemy as sa

revision = '0010'
down_revision = '0009'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        'uploaded_files',
        sa.Column('id', sa.Uuid, primary_key=True, server_default=sa.text('gen_random_uuid()')),
        sa.Column('owner_id', sa.Text, sa.ForeignKey('users.id'), nullable=False),
        sa.Column('kind', sa.Text, nullable=False),
        sa.Column('content_type', sa.Text, nullable=False),
        sa.Column('size_bytes', sa.Integer, nullable=False),
        sa.Column('sha256', sa.Text, nullable=False),
        sa.Column('data', sa.LargeBinary, nullable=False),
        sa.Column('uploaded_at', sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint("kind IN ('id','licence','selfie')", name='ck_uploaded_files_kind'),
        sa.CheckConstraint("content_type IN ('image/jpeg','image/png','image/webp')", name='ck_uploaded_files_type'),
        sa.CheckConstraint('size_bytes > 0 AND size_bytes = octet_length(data)', name='ck_uploaded_files_size'),
    )
    op.create_index('ix_uploaded_files_owner', 'uploaded_files', ['owner_id'])


def downgrade():
    op.drop_index('ix_uploaded_files_owner', table_name='uploaded_files')
    op.drop_table('uploaded_files')
