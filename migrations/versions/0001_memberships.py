"""Create the memberships table with the database-level guards.

Revision ID: 0001
Revises:
Create Date: 2026-12-08
"""

from __future__ import annotations

from alembic import op

from crm.ddl import GUARD_FUNCTION, overlap_guard_statements

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None

CREATE_TABLE_SQL = """
CREATE TABLE memberships (
    id uuid NOT NULL,
    org_id uuid NOT NULL,
    site_id uuid,
    company_id uuid NOT NULL,
    tier varchar(32) NOT NULL,
    start_date date NOT NULL,
    end_date date NOT NULL,
    seat_count integer NOT NULL DEFAULT 1,
    annual_fee_fen integer NOT NULL DEFAULT 0,
    status varchar(16) NOT NULL DEFAULT 'pending',
    contract_id uuid,
    renewal_of_id uuid,
    created_at timestamptz NOT NULL DEFAULT now(),
    created_by uuid NOT NULL,
    updated_at timestamptz NOT NULL DEFAULT now(),
    deleted_at timestamptz,
    CONSTRAINT memberships_pkey PRIMARY KEY (id),
    CONSTRAINT ck_membership_period_order CHECK (end_date >= start_date),
    CONSTRAINT ck_membership_seat_positive CHECK (seat_count > 0),
    CONSTRAINT ck_membership_fee_non_negative CHECK (annual_fee_fen >= 0),
    CONSTRAINT ck_membership_status CHECK (status IN ('pending', 'active', 'expired', 'cancelled')),
    CONSTRAINT fk_memberships_renewal_of FOREIGN KEY (renewal_of_id)
        REFERENCES memberships (id) ON DELETE SET NULL
)
"""

ADD_RENEWAL_UNIQUE_SQL = """
CREATE UNIQUE INDEX uq_membership_renewal_of
    ON memberships (renewal_of_id)
    WHERE deleted_at IS NULL AND renewal_of_id IS NOT NULL
"""

ADD_LOOKUP_INDEX_SQL = """
CREATE INDEX ix_memberships_org_company_start
    ON memberships (org_id, company_id, start_date)
"""


def upgrade() -> None:
    op.execute(CREATE_TABLE_SQL)
    for statement in overlap_guard_statements():
        op.execute(statement)
    op.execute(ADD_RENEWAL_UNIQUE_SQL)
    op.execute(ADD_LOOKUP_INDEX_SQL)


def downgrade() -> None:
    op.execute("DROP TABLE memberships")
    op.execute(f"DROP FUNCTION IF EXISTS {GUARD_FUNCTION}()")