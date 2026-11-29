# Attachments

Photos (receipts, GCash or bank transfer screenshots) and PDFs can be attached to:

- guest payments (at check-out, from the booking panel, or by the accountant on
  **Payments**);
- ledger entries: petty cash expenses, bills posted from **Due**, other money in or
  out, transfers and payouts (the 📎 button on any ledger row).

## How a file travels

Files never go through the API server or into PostgreSQL. The browser sends them
straight to a private **Cloudflare R2** bucket using short-lived presigned links:

1. The browser makes the photo smaller: at most 1600 px a side, JPEG, about 300 KB
   (`frontend/src/attachments/queue.ts`). PDFs are sent as they are.
2. `POST /attachments` with the owner, type and size. The API checks the user can see
   the payment or entry, that the type is JPEG/PNG/WebP/PDF and the size at most
   10 MB, saves an `uploading` row, and returns a PUT link valid for 15 minutes.
3. The browser PUTs the file to R2 (no sign-in header; the link is the permission).
4. `POST /attachments/{id}/done`. The API asks R2 for the file's size and reads its
   first bytes to check it really is what it says (`app.storage.sniff`). Only then
   is the row `ready` and shown. A refused file is deleted from R2.

Viewing: the list returns a GET link per file, valid for 5 minutes, only to users who
can see the payment or entry. Keys are `{tenant}/{branch}/{yyyy}/{mm}/{id}.{ext}`.

For development, `STORAGE_BACKEND=local` keeps files in a folder on the API server and
serves them through `/attachment-files/{token}` with links signed by `JWT_SECRET`
(see [[Configuration]]). Production refuses `local`, because Render's disk is wiped on
each deploy.

## Offline

Every file goes through a queue kept in IndexedDB, online or not. A payment's or petty
cash entry's id is chosen on the device, so a photo taken offline already knows what it
belongs to. When the internet is back, the outbox sends the change first, then the
photo follows (while the server still answers 404 for the owner, the photo waits).
Files not sent yet show as "Not sent yet" with a preview.

## Rules

| Rule | Where |
| --- | --- |
| Who can see / add | whoever can see the payment (branch access) or ledger entry (admins and accountants: all; desk: their petty cash) |
| Who can remove | the uploader, a manager of the branch, or an admin, with a note. Nothing is deleted: the row is marked removed |
| Locked | once a payment is **verified**, or a ledger entry is **voided**, files cannot be removed, only replaced with a required note. The original stays, marked "Replaced: note" |
| Limits | JPEG, PNG, WebP, PDF; 10 MB each; 10 files per payment or entry |
| Clean-up | `python -m app.cli clean-uploads` removes uploads never finished after a day ([[CLI]]) |

Setup of the R2 bucket, its CORS rule and API token is in `docs/deploy.md`, step 6.
