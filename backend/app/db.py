import uuid
from collections.abc import Iterator

from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session, sessionmaker

from app.config import settings

engine = create_engine(settings.database_url, pool_pre_ping=True)
SessionLocal = sessionmaker(engine, expire_on_commit=False)

# The database owner: migrations and the command-line tools only, never API requests.
owner_engine = (
    engine
    if settings.owner_url == settings.database_url
    else create_engine(settings.owner_url, pool_pre_ping=True)
)
OwnerSessionLocal = sessionmaker(owner_engine, expire_on_commit=False)

APP_ROLE = "banahaw_app"


def set_tenant(session: Session, tenant_id: uuid.UUID) -> None:
    """Scope this transaction to one tenant; row-level security reads this setting."""
    session.execute(text("SELECT set_config('app.tenant_id', :tid, true)"), {"tid": str(tenant_id)})


def use_app_role(session: Session) -> None:
    """Run the rest of this transaction as the non-owner app role, so row-level
    security applies even if the connection user owns the tables (migration 0003)."""
    session.execute(text(f"SET LOCAL ROLE {APP_ROLE}"))


def get_session() -> Iterator[Session]:
    with SessionLocal() as session:
        yield session


def login_role_problems(session: Session) -> list[str]:
    """Why the API's database login is stronger than it should be (empty if all is well).

    Row-level security keeps spas apart only for a login that does not own the tables and
    cannot bypass it. The API also switches to the app role on every request, but a login
    that is still the owner could switch back."""
    row = session.execute(
        text(
            "SELECT r.rolsuper, r.rolbypassrls, "
            "EXISTS (SELECT 1 FROM pg_tables t WHERE t.schemaname = 'public' "
            "        AND t.tableowner = current_user) "
            "FROM pg_roles r WHERE r.rolname = current_user"
        )
    ).one()
    problems = []
    if row[0]:
        problems.append("is a superuser")
    if row[1]:
        problems.append("can bypass row-level security")
    if row[2]:
        problems.append("owns the tables")
    return problems
