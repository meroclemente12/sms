"""Photos and PDFs attached to guest payments and ledger entries.

Uploading takes three steps, so the file goes straight from the phone or computer to
storage and never through this server (see app.storage):

  1. ``POST /attachments``: say what is being attached to what. The API checks access,
     type and size, and answers with a short-lived upload link.
  2. The browser PUTs the file to that link.
  3. ``POST /attachments/{id}/done``: the API checks the file arrived, is not too big,
     and really is a JPEG, PNG, WebP or PDF. Only then is it shown.

Who can do what:
  * whoever can see the payment or ledger entry can see its files and add more (the
    desk only sees its branches' payments and petty cash; accountants and admins see
    every account);
  * the person who added a file, a manager of the branch or an admin can remove it,
    with a note, until the payment is verified (or the entry voided);
  * after that the files are locked: they can only be replaced, with a note, and the
    original stays listed as replaced.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Annotated, Literal

import jwt
from fastapi import APIRouter, HTTPException, Query, Request, Response
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.api.deps import Staff, StaffSession
from app.api.funds import _visible
from app.attachments import MAX_PER_OWNER
from app.models import (
    Attachment,
    AttachmentStatus,
    FundAccount,
    FundTransaction,
    Payment,
    PaymentStatus,
    User,
    UserRole,
)
from app.storage import (
    EXTENSIONS,
    MAX_BYTES,
    UPLOAD_SECONDS,
    LocalStorage,
    Storage,
    StorageError,
    get_storage,
    object_key,
    read_local_token,
    sniff,
)

router = APIRouter(tags=["attachments"])

OwnerType = Literal["payment", "fund_transaction"]


def _storage() -> Storage:
    s = get_storage()
    if s is None:
        raise HTTPException(503, "Photo storage is not set up yet. Ask an admin.")
    return s


@dataclass
class Owner:
    type: OwnerType
    id: uuid.UUID
    branch_id: uuid.UUID
    locked_because: str | None


def _owner(session: Session, staff: Staff, kind: OwnerType, owner_id: uuid.UUID) -> Owner:
    """The payment or ledger entry, if this user can see it (404 otherwise)."""
    if kind == "payment":
        p = session.get(Payment, owner_id)
        if p is None or not staff.can_access_branch(p.branch_id):
            raise HTTPException(404, "Payment not found")
        locked = "The payment was verified" if p.status == PaymentStatus.verified else None
        return Owner(kind, p.id, p.branch_id, locked)
    t = session.get(FundTransaction, owner_id)
    account = session.get(FundAccount, t.account_id) if t else None
    if t is None or account is None or not _visible(staff, account):
        raise HTTPException(404, "Entry not found")
    locked = "The entry was voided" if t.voided_at is not None else None
    return Owner(kind, t.id, t.branch_id or account.branch_id, locked)


def _owner_of(session: Session, staff: Staff, a: Attachment) -> Owner:
    if a.payment_id:
        return _owner(session, staff, "payment", a.payment_id)
    assert a.fund_transaction_id is not None
    return _owner(session, staff, "fund_transaction", a.fund_transaction_id)


def _owner_filter(kind: OwnerType, owner_id: uuid.UUID):
    col = Attachment.payment_id if kind == "payment" else Attachment.fund_transaction_id
    return col == owner_id


def _may_remove(staff: Staff, a: Attachment, owner: Owner) -> bool:
    if owner.locked_because or a.removed_at is not None or a.status != AttachmentStatus.ready:
        return False
    if staff.role in (UserRole.admin, UserRole.manager):
        return staff.can_access_branch(owner.branch_id)
    return a.uploaded_by == staff.user.id


class AttachmentOut(BaseModel):
    id: uuid.UUID
    owner_type: OwnerType
    owner_id: uuid.UUID
    content_type: str
    size_bytes: int
    filename: str | None
    status: str
    uploaded_by_name: str | None
    uploaded_at: datetime | None
    # A link to open the file, valid for a few minutes. None until the file arrived.
    url: str | None
    replaces_id: uuid.UUID | None
    removed: bool
    removed_at: datetime | None
    removed_by_name: str | None
    remove_note: str | None
    can_remove: bool


def _out(
    session: Session, staff: Staff, rows: list[Attachment], owner: Owner
) -> list[AttachmentOut]:
    user_ids = {u for a in rows for u in (a.uploaded_by, a.removed_by) if u}
    names = (
        dict(session.execute(select(User.id, User.name).where(User.id.in_(user_ids))).all())
        if user_ids
        else {}
    )
    store = get_storage()
    return [
        AttachmentOut(
            id=a.id,
            owner_type=owner.type,
            owner_id=owner.id,
            content_type=a.content_type,
            size_bytes=a.size_bytes,
            filename=a.filename,
            status=a.status,
            uploaded_by_name=names.get(a.uploaded_by) if a.uploaded_by else None,
            uploaded_at=a.uploaded_at,
            url=(
                store.view_url(a.object_key, a.content_type, a.filename)
                if store and a.status == AttachmentStatus.ready
                else None
            ),
            replaces_id=a.replaces_id,
            removed=a.removed_at is not None,
            removed_at=a.removed_at,
            removed_by_name=names.get(a.removed_by) if a.removed_by else None,
            remove_note=a.remove_note,
            can_remove=_may_remove(staff, a, owner),
        )
        for a in rows
    ]


# --- Settings --------------------------------------------------------------------------


class ConfigOut(BaseModel):
    enabled: bool
    max_bytes: int
    content_types: list[str]


@router.get("/attachments/config", response_model=ConfigOut)
def attachment_config(ctx: StaffSession) -> ConfigOut:
    return ConfigOut(
        enabled=get_storage() is not None, max_bytes=MAX_BYTES, content_types=list(EXTENSIONS)
    )


# --- Listing ---------------------------------------------------------------------------


class AttachmentList(BaseModel):
    items: list[AttachmentOut]
    can_add: bool
    # Why files can no longer be removed (only replaced), if they are locked.
    locked_because: str | None
    enabled: bool


@router.get("/attachments", response_model=AttachmentList)
def list_attachments(
    ctx: StaffSession,
    owner_type: OwnerType,
    owner_id: uuid.UUID,
    include_removed: Annotated[bool, Query(description="Also removed and replaced files")] = False,
) -> AttachmentList:
    session, staff = ctx
    owner = _owner(session, staff, owner_type, owner_id)
    q = (
        select(Attachment)
        .where(_owner_filter(owner_type, owner_id), Attachment.status == AttachmentStatus.ready)
        .order_by(Attachment.uploaded_at, Attachment.id)
    )
    if not include_removed:
        q = q.where(Attachment.removed_at.is_(None))
    rows = list(session.scalars(q))
    live = sum(1 for a in rows if a.removed_at is None)
    return AttachmentList(
        items=_out(session, staff, rows, owner),
        can_add=get_storage() is not None and live < MAX_PER_OWNER,
        locked_because=owner.locked_because,
        enabled=get_storage() is not None,
    )


# --- Uploading -------------------------------------------------------------------------


class UploadIn(BaseModel):
    id: uuid.UUID | None = Field(
        default=None, description="Chosen by the device, so an upload retried is kept once"
    )
    owner_type: OwnerType
    owner_id: uuid.UUID
    content_type: str = Field(max_length=100)
    size_bytes: int = Field(gt=0)
    filename: str | None = Field(default=None, max_length=200)
    # Replace this file (required once the files are locked).
    replaces_id: uuid.UUID | None = None
    note: str | None = Field(default=None, max_length=500)


class UploadOut(BaseModel):
    attachment: AttachmentOut
    # PUT the file here with these headers. Empty when the file is already in.
    upload_url: str
    upload_headers: dict[str, str]
    expires_in: int


def _type_and_size(content_type: str, size: int) -> str:
    ct = content_type.split(";")[0].strip().lower()
    if ct == "image/jpg":
        ct = "image/jpeg"
    if ct not in EXTENSIONS:
        raise HTTPException(422, "Only photos (JPEG, PNG, WebP) and PDF files can be attached")
    if size > MAX_BYTES:
        raise HTTPException(422, f"The file is too big. The limit is {MAX_BYTES // 2**20} MB.")
    return ct


@router.post("/attachments", response_model=UploadOut, status_code=201)
def start_upload(ctx: StaffSession, body: UploadIn) -> UploadOut:
    session, staff = ctx
    store = _storage()
    owner = _owner(session, staff, body.owner_type, body.owner_id)
    if body.id is not None and (a := session.get(Attachment, body.id)) is not None:
        # Sent again (the answer was lost, or the upload is being retried).
        if a.uploaded_by != staff.user.id or _owner_of(session, staff, a).id != owner.id:
            raise HTTPException(409, "That upload id is already used")
        url, headers = ("", {})
        if a.status == AttachmentStatus.uploading:
            url, headers = store.upload_url(a.object_key, a.content_type)
        return UploadOut(
            attachment=_out(session, staff, [a], owner)[0],
            upload_url=url,
            upload_headers=headers,
            expires_in=UPLOAD_SECONDS,
        )

    ct = _type_and_size(body.content_type, body.size_bytes)
    note = (body.note or "").strip() or None
    if body.replaces_id:
        old = session.get(Attachment, body.replaces_id)
        if (
            old is None
            or old.status != AttachmentStatus.ready
            or _owner_of(session, staff, old).id != owner.id
        ):
            raise HTTPException(404, "The file to replace was not found")
        if old.removed_at is not None:
            raise HTTPException(422, "That file was already removed or replaced")
        if owner.locked_because and not note:
            raise HTTPException(422, f"{owner.locked_because}: say why the file is replaced")
    live = session.scalar(
        select(func.count()).where(
            _owner_filter(owner.type, owner.id),
            Attachment.removed_at.is_(None),
            Attachment.status == AttachmentStatus.ready,
        )
    )
    if not body.replaces_id and live >= MAX_PER_OWNER:
        raise HTTPException(422, f"At most {MAX_PER_OWNER} files can be attached")

    aid = body.id or uuid.uuid4()
    a = Attachment(
        id=aid,
        tenant_id=staff.tenant_id,
        branch_id=owner.branch_id,
        payment_id=owner.id if owner.type == "payment" else None,
        fund_transaction_id=owner.id if owner.type == "fund_transaction" else None,
        object_key=object_key(staff.tenant_id, owner.branch_id, aid, ct),
        content_type=ct,
        size_bytes=body.size_bytes,
        filename=(body.filename or "").strip()[:200] or None,
        status=AttachmentStatus.uploading,
        uploaded_by=staff.user.id,
        replaces_id=body.replaces_id,
        attributes={"note": note} if note else {},
    )
    session.add(a)
    session.flush()
    url, headers = store.upload_url(a.object_key, ct)
    return UploadOut(
        attachment=_out(session, staff, [a], owner)[0],
        upload_url=url,
        upload_headers=headers,
        expires_in=UPLOAD_SECONDS,
    )


def _upload(session: Session, staff: Staff, attachment_id: uuid.UUID) -> Attachment:
    a = session.get(Attachment, attachment_id)
    if a is None:
        raise HTTPException(404, "File not found")
    _owner_of(session, staff, a)  # 404 if this user cannot see it
    return a


@router.post("/attachments/{attachment_id}/done", response_model=AttachmentOut)
def finish_upload(ctx: StaffSession, attachment_id: uuid.UUID) -> AttachmentOut:
    """The file was sent: check it and show it."""
    session, staff = ctx
    store = _storage()
    a = _upload(session, staff, attachment_id)
    owner = _owner_of(session, staff, a)
    if a.status == AttachmentStatus.ready:
        return _out(session, staff, [a], owner)[0]
    if a.uploaded_by != staff.user.id:
        raise HTTPException(403, "Only the person sending the file can finish it")
    try:
        size = store.size(a.object_key)
        if size is None:
            raise HTTPException(409, "The file has not arrived yet. Send it again.")
        problem = None
        if size > MAX_BYTES:
            problem = f"The file is too big. The limit is {MAX_BYTES // 2**20} MB."
        elif sniff(store.head(a.object_key)) != a.content_type:
            problem = "That file is not a photo or PDF it says it is"
        if problem:
            # The row stays "uploading" (never shown); clean-uploads removes it later.
            store.delete(a.object_key)
            raise HTTPException(422, problem)
    except StorageError as e:
        raise HTTPException(502, str(e)) from e
    now = datetime.now(UTC)
    a.size_bytes = size
    a.status = AttachmentStatus.ready
    a.uploaded_at = now
    if a.replaces_id:
        old = session.get(Attachment, a.replaces_id)
        if old is not None and old.removed_at is None:
            old.removed_at = now
            old.removed_by = staff.user.id
            note = (a.attributes or {}).get("note")
            old.remove_note = f"Replaced: {note}" if note else "Replaced"
    session.flush()
    return _out(session, staff, [a], owner)[0]


class RemoveIn(BaseModel):
    note: str = Field(min_length=1, max_length=500)


@router.post("/attachments/{attachment_id}/remove", response_model=AttachmentOut)
def remove_attachment(ctx: StaffSession, attachment_id: uuid.UUID, body: RemoveIn) -> AttachmentOut:
    """Take a file off (wrong photo). It is kept, marked removed, with the note."""
    session, staff = ctx
    a = _upload(session, staff, attachment_id)
    owner = _owner_of(session, staff, a)
    if owner.locked_because:
        raise HTTPException(
            422, f"{owner.locked_because}, so its files can only be replaced, not removed"
        )
    if not _may_remove(staff, a, owner):
        raise HTTPException(403, "Only the person who added it, a manager or an admin can")
    a.removed_at = datetime.now(UTC)
    a.removed_by = staff.user.id
    a.remove_note = body.note.strip()
    session.flush()
    return _out(session, staff, [a], owner)[0]


# --- Local storage links (development) -------------------------------------------------


def _local() -> LocalStorage:
    store = get_storage()
    if not isinstance(store, LocalStorage):
        raise HTTPException(404, "Not found")
    return store


@router.put("/attachment-files/{token}", status_code=200, include_in_schema=False)
async def local_put(token: str, request: Request) -> dict[str, str]:
    store = _local()
    try:
        claims = read_local_token(token, "put")
    except jwt.InvalidTokenError as e:
        raise HTTPException(403, "This upload link has expired") from e
    if request.headers.get("content-type", "").split(";")[0].strip() != claims["ct"]:
        raise HTTPException(400, "Wrong Content-Type")
    data = bytearray()
    async for chunk in request.stream():
        data += chunk
        if len(data) > MAX_BYTES:
            raise HTTPException(413, "The file is too big")
    store.write(claims["k"], bytes(data))
    return {"status": "ok"}


@router.get("/attachment-files/{token}", include_in_schema=False)
def local_get(token: str) -> Response:
    store = _local()
    try:
        claims = read_local_token(token, "get")
        data = store.read(claims["k"])
    except (jwt.InvalidTokenError, FileNotFoundError) as e:
        raise HTTPException(403, "This link has expired. Open the photo again.") from e
    return Response(
        data,
        media_type=claims["ct"],
        headers={
            "Content-Disposition": claims["cd"],
            "Cache-Control": "private, max-age=300",
            "X-Content-Type-Options": "nosniff",
        },
    )
