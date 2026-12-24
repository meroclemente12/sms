"""The API's database login (banahaw_app) can work with spa data but not change the
schema's bookkeeping, create spas, or get round row-level security."""

import pytest
from sqlalchemy import text
from sqlalchemy.exc import ProgrammingError

from app.db import login_role_problems


def _as_app(conn):
    conn.execute(text("SET LOCAL ROLE banahaw_app"))


@pytest.mark.parametrize(
    "sql",
    [
        "UPDATE alembic_version SET version_num = version_num",
        "DELETE FROM alembic_version",
        "INSERT INTO tenants (id, name, slug) VALUES (gen_random_uuid(), 'X', 'x-spa')",
        "UPDATE tenants SET active = false",
        "DELETE FROM tenants",
    ],
)
def test_app_login_cannot_change_bookkeeping_or_spas(engine, sql):
    with engine.connect() as conn, conn.begin():
        _as_app(conn)
        with pytest.raises(ProgrammingError, match="permission denied"):
            conn.execute(text(sql))


def test_app_login_reads_what_it_needs(engine):
    with engine.connect() as conn, conn.begin():
        _as_app(conn)
        conn.execute(text("SELECT version_num FROM alembic_version")).all()
        conn.execute(text("SELECT tenant_id_for_slug('nobody')")).all()
        conn.execute(text("DELETE FROM login_throttle WHERE key = 'none'"))


def test_every_spa_table_has_row_level_security(engine):
    with engine.connect() as conn:
        missing = (
            conn.execute(
                text(
                    "SELECT c.relname FROM pg_class c "
                    "JOIN pg_namespace n ON n.oid = c.relnamespace "
                    "JOIN information_schema.columns k "
                    "  ON k.table_schema = 'public' AND k.table_name = c.relname "
                    "  AND k.column_name = 'tenant_id' "
                    "WHERE n.nspname = 'public' AND c.relkind = 'r' AND ("
                    "  NOT c.relrowsecurity "
                    "  OR NOT EXISTS (SELECT 1 FROM pg_policy p WHERE p.polrelid = c.oid))"
                )
            )
            .scalars()
            .all()
        )
    assert missing == []


def test_login_check_flags_the_owner_but_not_the_app_role(engine):
    with engine.connect() as conn, conn.begin():
        from sqlalchemy.orm import Session

        s = Session(bind=conn)
        assert login_role_problems(s)  # the tests sign in as the owner
        s.execute(text("SET LOCAL ROLE banahaw_app"))
        assert login_role_problems(s) == []
