"""Database objects that enforce the membership overlap invariant.

The ticket asks for a PostgreSQL EXCLUDE constraint. The deployment image may
not ship contrib, so this module probes the server and installs the best
available equivalent:

* btree_gist present -> a real EXCLUDE USING gist constraint on
  (company_id WITH =, daterange(start_date, end_date, '[]') WITH &&)
  for live rows (WHERE deleted_at IS NULL);
* btree_gist absent  -> a PL/pgSQL trigger that takes a transaction-scoped
  advisory lock on the company and raises SQLSTATE 23P01 (the same
  exclusion_violation class) with the conflicting membership id in DETAIL.

Both paths reject overlapping periods with the same SQLSTATE, and the service
maps both to CRM_MEMBERSHIP_OVERLAP with details.conflict_membership_id. The
mode is logged by the migration as "overlap_guard=exclude" or
"overlap_guard=trigger(btree_gist unavailable)" and written to docs/checks/.
"""

from __future__ import annotations

import re

from sqlalchemy.exc import SQLAlchemyError

GUARD_FUNCTION = "crm_membership_overlap_guard"
GUARD_TRIGGER = "trg_crm_membership_overlap"
EXCLUDE_CONSTRAINT = "ex_membership_period_overlap"
OVERLAP_SQLSTATE = "23P01"
BTREE_GIST_EXTENSION = "btree_gist"

_SCHEMA_PATTERN = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")


def _prefix(schema: str | None) -> str:
    if schema is None:
        return ""
    if not _SCHEMA_PATTERN.fullmatch(schema):
        raise ValueError("schema must be a plain SQL identifier")
    return f"{schema}."


def btree_gist_available(connection) -> bool:
    """True when the server ships the btree_gist extension control file."""
    return bool(
        connection.exec_driver_sql(
            "SELECT count(*) FROM pg_available_extensions WHERE name = 'btree_gist'"
        ).scalar()
    )


def _btree_gist_installed(connection) -> bool:
    return bool(
        connection.exec_driver_sql(
            "SELECT count(*) FROM pg_extension WHERE extname = 'btree_gist'"
        ).scalar()
    )


def install_btree_gist(connection) -> bool:
    """Try to create the extension inside a savepoint.

    A server without contrib raises here; the savepoint is rolled back and the
    migration continues with the trigger fallback, so a missing extension never
    aborts the migration.
    """
    if not btree_gist_available(connection):
        return False
    if _btree_gist_installed(connection):
        return True
    try:
        with connection.begin_nested():
            connection.exec_driver_sql(f"CREATE EXTENSION {BTREE_GIST_EXTENSION}")
    except SQLAlchemyError:
        return False
    return _btree_gist_installed(connection)


def overlap_guard_mode(connection) -> str:
    """Return "exclude" when a real exclusion constraint can be installed."""
    return "exclude" if install_btree_gist(connection) else "trigger"


def mode_label(mode: str) -> str:
    if mode == "exclude":
        return "exclude"
    return "trigger(btree_gist unavailable)"


def exclude_statements(schema: str | None = None) -> list[str]:
    """DDL for the native EXCLUDE constraint (needs btree_gist)."""
    target = _prefix(schema)
    return [
        f"""
ALTER TABLE {target}memberships
    ADD CONSTRAINT {EXCLUDE_CONSTRAINT}
    EXCLUDE USING gist (
        company_id WITH =,
        daterange(start_date, end_date, '[]') WITH &&
    ) WHERE (deleted_at IS NULL)
"""
    ]


def trigger_statements(schema: str | None = None) -> list[str]:
    """DDL for the equivalent trigger used when btree_gist is unavailable."""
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
            USING ERRCODE = '{OVERLAP_SQLSTATE}',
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


def install_overlap_guard(connection, schema: str | None = None) -> str:
    """Probe the server, install the best guard, return the chosen mode."""
    mode = overlap_guard_mode(connection)
    statements = exclude_statements(schema) if mode == "exclude" else trigger_statements(schema)
    for statement in statements:
        # The trigger body contains a literal percent sign; the driver
        # placeholder parser needs it doubled even without bound parameters.
        connection.exec_driver_sql(statement.replace("%", "%%"))
    return mode
