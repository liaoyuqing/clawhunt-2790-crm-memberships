"""Database objects that enforce membership invariants.

PostgreSQL 16 expresses overlapping-period protection as an exclusion
constraint, which needs the btree_gist extension for uuid equality. The target
image does not ship contrib, so the same guarantee is implemented as a
PL/pgSQL trigger that raises SQLSTATE 23P01 (exclusion_violation): the class
psycopg reports for a real exclusion constraint, and which the API turns into
CRM_MEMBERSHIP_OVERLAP.

Concurrent writers are serialized by a transaction-scoped advisory lock taken
on the company before the overlap query runs, so two transactions cannot both
commit an overlapping period for one company. These statements are the single
source of truth shared by the Alembic migration and the test bootstrap.
"""

from __future__ import annotations

import re

GUARD_FUNCTION = "crm_membership_overlap_guard"
GUARD_TRIGGER = "trg_crm_membership_overlap"
_SCHEMA_PATTERN = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")


def _prefix(schema: str | None) -> str:
    if schema is None:
        return ""
    if not _SCHEMA_PATTERN.fullmatch(schema):
        raise ValueError("schema must be a plain SQL identifier")
    return f"{schema}."


def overlap_guard_statements(schema: str | None = None) -> list[str]:
    """Return the DDL that installs the overlap guard.

    With schema=None the names stay unqualified and follow the session's
    search_path, which is how the Alembic migration applies them.
    """
    target = _prefix(schema)
    function_sql = f"""
CREATE OR REPLACE FUNCTION {target}{GUARD_FUNCTION}() RETURNS trigger
LANGUAGE plpgsql AS $guard$
DECLARE
    conflict_id uuid;
BEGIN
    PERFORM pg_advisory_xact_lock(hashtextextended(NEW.company_id::text, 2790));
    SELECT m.id INTO conflict_id
    FROM {target}memberships m
    WHERE m.company_id = NEW.company_id
      AND m.deleted_at IS NULL
      AND m.id <> NEW.id
      AND daterange(m.start_date, m.end_date, '[]')
          && daterange(NEW.start_date, NEW.end_date, '[]')
    ORDER BY m.start_date, m.id
    LIMIT 1;
    IF conflict_id IS NOT NULL THEN
        RAISE EXCEPTION 'membership period overlaps membership %', conflict_id
            USING ERRCODE = '23P01',
                  DETAIL = 'conflict_membership_id=' || conflict_id::text,
                  HINT = 'Pick a period that does not overlap a live membership of the same company.';
    END IF;
    RETURN NEW;
END;
$guard$
"""
    trigger_sql = f"""
DROP TRIGGER IF EXISTS {GUARD_TRIGGER} ON {target}memberships;
CREATE TRIGGER {GUARD_TRIGGER}
    BEFORE INSERT OR UPDATE OF company_id, start_date, end_date, deleted_at
    ON {target}memberships
    FOR EACH ROW EXECUTE FUNCTION {target}{GUARD_FUNCTION}()
"""
    return [function_sql, trigger_sql]
