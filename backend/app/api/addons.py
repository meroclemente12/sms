"""Add-ons: set up by an admin (name, minutes, price, commission), priced per branch by a
manager, and added to a guest's service by the desk."""

from __future__ import annotations

import uuid
from decimal import Decimal

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select

from app.addons import add_addon, remove_addon
from app.api.bookings import BookingOut, _booking, _out
from app.api.deps import AdminSession, DeskSession, ManagerSession, StaffSession, ensure_branch
from app.models import Addon, BookingItem, BookingItemAddon, BranchAddonPrice
from app.scheduling import NotAvailable

router = APIRouter(tags=["add-ons"])


class AddonIn(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    description: str | None = None
    duration_min: int = Field(ge=0, le=240)
    price: Decimal = Field(ge=0)
    commission: Decimal = Field(default=Decimal(0), ge=0)
    sort_order: int = 0
    active: bool = True


class AddonOut(AddonIn):
    id: uuid.UUID


@router.get("/addons", response_model=list[AddonOut])
def list_addons(ctx: StaffSession) -> list[Addon]:
    session, _ = ctx
    return list(session.scalars(select(Addon).order_by(Addon.sort_order, Addon.name)))


@router.post("/addons", response_model=AddonOut, status_code=201)
def create_addon(ctx: AdminSession, body: AddonIn) -> Addon:
    session, staff = ctx
    a = Addon(tenant_id=staff.tenant_id, **body.model_dump())
    session.add(a)
    session.flush()
    return a


@router.put("/addons/{addon_id}", response_model=AddonOut)
def update_addon(ctx: AdminSession, addon_id: uuid.UUID, body: AddonIn) -> Addon:
    session, _ = ctx
    a = session.get(Addon, addon_id)
    if a is None:
        raise HTTPException(404, "Add-on not found")
    for k, v in body.model_dump().items():
        setattr(a, k, v)
    session.flush()
    return a


class BranchAddonOut(BaseModel):
    addon_id: uuid.UUID
    name: str
    description: str | None
    duration_min: int
    default_price: Decimal
    branch_price: Decimal | None
    offered: bool
    active: bool


class BranchAddonIn(BaseModel):
    price: Decimal | None = Field(default=None, ge=0, description="Empty = the default price")
    offered: bool = True


@router.get("/branches/{branch_id}/addons", response_model=list[BranchAddonOut])
def branch_addons(ctx: StaffSession, branch_id: uuid.UUID) -> list[BranchAddonOut]:
    """Every add-on with this branch's price and whether it is offered here."""
    session, staff = ctx
    ensure_branch(session, staff, branch_id)
    rows = {
        r.addon_id: r
        for r in session.scalars(
            select(BranchAddonPrice).where(BranchAddonPrice.branch_id == branch_id)
        )
    }
    out = []
    for a in session.scalars(select(Addon).order_by(Addon.sort_order, Addon.name)):
        r = rows.get(a.id)
        out.append(
            BranchAddonOut(
                addon_id=a.id,
                name=a.name,
                description=a.description,
                duration_min=a.duration_min,
                default_price=a.price,
                branch_price=r.price if r else None,
                offered=r.offered if r else True,
                active=a.active,
            )
        )
    return out


@router.put("/branches/{branch_id}/addons/{addon_id}", status_code=204)
def set_branch_addon(
    ctx: ManagerSession, branch_id: uuid.UUID, addon_id: uuid.UUID, body: BranchAddonIn
) -> None:
    session, staff = ctx
    ensure_branch(session, staff, branch_id)
    if session.get(Addon, addon_id) is None:
        raise HTTPException(404, "Add-on not found")
    row = session.scalar(
        select(BranchAddonPrice).where(
            BranchAddonPrice.branch_id == branch_id, BranchAddonPrice.addon_id == addon_id
        )
    )
    if row is None:
        row = BranchAddonPrice(tenant_id=staff.tenant_id, branch_id=branch_id, addon_id=addon_id)
        session.add(row)
    row.price = body.price
    row.offered = body.offered
    session.flush()


class AddIn(BaseModel):
    addon_id: uuid.UUID


@router.post("/bookings/{booking_id}/items/{item_id}/addons", response_model=BookingOut)
def post_addon(
    ctx: DeskSession, booking_id: uuid.UUID, item_id: uuid.UUID, body: AddIn
) -> BookingOut:
    """Add an add-on to one guest's service. It makes their service longer; refused if
    their therapist or bed is booked right after."""
    db, staff = ctx
    booking = _booking(db, staff, booking_id)
    item = db.get(BookingItem, item_id)
    if item is None or item.booking_id != booking.id:
        raise HTTPException(404, "Guest not found in this booking")
    try:
        add_addon(db, item, body.addon_id, staff.user.id)
    except (NotAvailable, ValueError) as e:
        raise HTTPException(422, str(e)) from e
    db.refresh(booking)
    return _out(db, booking, with_events=True)


@router.delete("/bookings/{booking_id}/addons/{line_id}", response_model=BookingOut)
def delete_addon(ctx: DeskSession, booking_id: uuid.UUID, line_id: uuid.UUID) -> BookingOut:
    db, staff = ctx
    booking = _booking(db, staff, booking_id)
    line = db.get(BookingItemAddon, line_id)
    if line is None or line.item.booking_id != booking.id:
        raise HTTPException(404, "Add-on not found in this booking")
    try:
        remove_addon(db, line, staff.user.id)
    except (NotAvailable, ValueError) as e:
        raise HTTPException(422, str(e)) from e
    db.refresh(booking)
    return _out(db, booking, with_events=True)
