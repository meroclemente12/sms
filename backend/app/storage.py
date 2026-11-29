"""Where attached photos and PDFs are kept.

Files never pass through the database. The browser sends a file straight to storage with
a short-lived upload link, and opens it with a short-lived view link; the API only hands
out those links (to staff allowed to see the transaction) and checks the file once it
has arrived.

* ``R2Storage``: a private Cloudflare R2 bucket, through its S3-compatible API with
  presigned URLs. Used in production.
* ``LocalStorage``: files in a folder on this server, with links to this API signed
  with the JWT secret. For development and Docker only.
"""

from __future__ import annotations

import os
import uuid
from datetime import UTC, datetime, timedelta
from functools import lru_cache
from pathlib import Path
from typing import Protocol
from urllib.parse import quote

import jwt

from app.config import settings

# How long links stay valid. An upload link only has to last until the file is sent;
# a view link until the photo is opened (it is asked for again on the next visit).
UPLOAD_SECONDS = 15 * 60
VIEW_SECONDS = 5 * 60

MAX_BYTES = 10 * 1024 * 1024
EXTENSIONS = {
    "image/jpeg": "jpg",
    "image/png": "png",
    "image/webp": "webp",
    "application/pdf": "pdf",
}


class StorageError(RuntimeError):
    pass


def sniff(head: bytes) -> str | None:
    """The real type of a file from its first bytes (what it claims to be is not enough)."""
    if head.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return "image/webp"
    if head.startswith(b"%PDF-"):
        return "application/pdf"
    return None


def object_key(
    tenant_id: uuid.UUID, branch_id: uuid.UUID, attachment_id: uuid.UUID, content_type: str
) -> str:
    now = datetime.now(UTC)
    ext = EXTENSIONS[content_type]
    return f"{tenant_id}/{branch_id}/{now:%Y}/{now:%m}/{attachment_id}.{ext}"


def _disposition(filename: str | None, ext: str) -> str:
    name = (filename or f"attachment.{ext}").replace('"', "").replace("\\", "")
    ascii_name = name.encode("ascii", "ignore").decode() or f"attachment.{ext}"
    return f"inline; filename=\"{ascii_name}\"; filename*=UTF-8''{quote(name)}"


class Storage(Protocol):
    def upload_url(self, key: str, content_type: str) -> tuple[str, dict[str, str]]:
        """A link to PUT the file to, and the headers to send with it."""
        ...

    def view_url(self, key: str, content_type: str, filename: str | None) -> str: ...

    def size(self, key: str) -> int | None:
        """The stored file's size, or None if it is not there."""
        ...

    def head(self, key: str, n: int = 16) -> bytes: ...

    def delete(self, key: str) -> None: ...


class R2Storage:
    def __init__(self, account_id: str, access_key_id: str, secret: str, bucket: str) -> None:
        import boto3  # noqa: PLC0415  (only needed when R2 is used)
        from botocore.config import Config  # noqa: PLC0415

        self.bucket = bucket
        self.client = boto3.client(
            "s3",
            endpoint_url=f"https://{account_id}.r2.cloudflarestorage.com",
            aws_access_key_id=access_key_id,
            aws_secret_access_key=secret,
            region_name="auto",
            config=Config(signature_version="s3v4", retries={"max_attempts": 3}),
        )

    def upload_url(self, key: str, content_type: str) -> tuple[str, dict[str, str]]:
        url = self.client.generate_presigned_url(
            "put_object",
            Params={"Bucket": self.bucket, "Key": key, "ContentType": content_type},
            ExpiresIn=UPLOAD_SECONDS,
        )
        return url, {"Content-Type": content_type}

    def view_url(self, key: str, content_type: str, filename: str | None) -> str:
        return self.client.generate_presigned_url(
            "get_object",
            Params={
                "Bucket": self.bucket,
                "Key": key,
                "ResponseContentType": content_type,
                "ResponseContentDisposition": _disposition(filename, EXTENSIONS[content_type]),
            },
            ExpiresIn=VIEW_SECONDS,
        )

    def size(self, key: str) -> int | None:
        from botocore.exceptions import ClientError  # noqa: PLC0415

        try:
            return int(self.client.head_object(Bucket=self.bucket, Key=key)["ContentLength"])
        except ClientError as e:
            if e.response.get("Error", {}).get("Code") in ("404", "NoSuchKey", "NotFound"):
                return None
            raise StorageError("Photo storage could not be reached. Try again.") from e

    def head(self, key: str, n: int = 16) -> bytes:
        r = self.client.get_object(Bucket=self.bucket, Key=key, Range=f"bytes=0-{n - 1}")
        return r["Body"].read()

    def delete(self, key: str) -> None:
        self.client.delete_object(Bucket=self.bucket, Key=key)


# --- Local folder (development) --------------------------------------------------------

_ALGO = "HS256"


def _local_token(purpose: str, key: str, seconds: int, **extra: str) -> str:
    exp = datetime.now(UTC) + timedelta(seconds=seconds)
    return jwt.encode(
        {"p": purpose, "k": key, "exp": exp, **extra}, settings.jwt_secret, algorithm=_ALGO
    )


def read_local_token(token: str, purpose: str) -> dict:
    """Raises ``jwt.InvalidTokenError`` for a bad, expired or wrong-purpose link."""
    data = jwt.decode(token, settings.jwt_secret, algorithms=[_ALGO], options={"require": ["exp"]})
    if data.get("p") != purpose:
        raise jwt.InvalidTokenError("wrong link")
    return data


class LocalStorage:
    def __init__(self, root: str, public_url: str) -> None:
        self.root = Path(root).resolve()
        self.public_url = public_url.rstrip("/")

    def path(self, key: str) -> Path:
        p = (self.root / key).resolve()
        if self.root not in p.parents:
            raise StorageError("Bad file name")
        return p

    def upload_url(self, key: str, content_type: str) -> tuple[str, dict[str, str]]:
        token = _local_token("put", key, UPLOAD_SECONDS, ct=content_type)
        return f"{self.public_url}/attachment-files/{token}", {"Content-Type": content_type}

    def view_url(self, key: str, content_type: str, filename: str | None) -> str:
        token = _local_token(
            "get",
            key,
            VIEW_SECONDS,
            ct=content_type,
            cd=_disposition(filename, EXTENSIONS[content_type]),
        )
        return f"{self.public_url}/attachment-files/{token}"

    def write(self, key: str, data: bytes) -> None:
        p = self.path(key)
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(p.suffix + ".part")
        tmp.write_bytes(data)
        os.replace(tmp, p)

    def read(self, key: str) -> bytes:
        return self.path(key).read_bytes()

    def size(self, key: str) -> int | None:
        p = self.path(key)
        return p.stat().st_size if p.is_file() else None

    def head(self, key: str, n: int = 16) -> bytes:
        with self.path(key).open("rb") as f:
            return f.read(n)

    def delete(self, key: str) -> None:
        self.path(key).unlink(missing_ok=True)


@lru_cache(maxsize=1)
def get_storage() -> Storage | None:
    """The configured storage, or None when attachments are turned off."""
    if settings.storage_backend == "r2":
        return R2Storage(
            settings.r2_account_id,
            settings.r2_access_key_id,
            settings.r2_secret_access_key,
            settings.r2_bucket,
        )
    if settings.storage_backend == "local":
        return LocalStorage(settings.local_storage_dir, settings.public_api_url)
    return None
