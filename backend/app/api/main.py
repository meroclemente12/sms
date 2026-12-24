"""HTTP API for the front desk."""

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.api import (
    addons,
    attachments,
    auth,
    bookings,
    clients,
    discounts,
    fund_plans,
    funds,
    memberships,
    offline,
    pay,
    payments,
    setup,
)
from app.config import settings
from app.db import SessionLocal, login_role_problems

log = logging.getLogger("uvicorn.error")


def check_database_login() -> list[str]:
    """Warn in the logs when the API signs in to the database as the owner."""
    try:
        with SessionLocal() as session:
            problems = login_role_problems(session)
    except Exception as e:  # noqa: BLE001  (the database may not be up yet; requests will say)
        log.warning("Could not check the database login: %s", e)
        return []
    if problems:
        log.warning(
            "DATABASE_URL signs in with a login that %s. Use the limited banahaw_app login "
            "for the API and put the owner in OWNER_DATABASE_URL (docs/deploy.md).",
            " and ".join(problems),
        )
    return problems


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    check_database_login()
    yield


app = FastAPI(title="Banahaw Reservations API", version="0.4.0", lifespan=lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=[o.strip() for o in settings.cors_origins.split(",") if o.strip()],
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


app.include_router(auth.router)
app.include_router(setup.router)
app.include_router(bookings.router)
app.include_router(clients.router)
app.include_router(memberships.router)
app.include_router(payments.router)
app.include_router(discounts.router)
app.include_router(pay.router)
app.include_router(funds.router)
app.include_router(fund_plans.router)
app.include_router(offline.router)
app.include_router(attachments.router)
app.include_router(addons.router)
