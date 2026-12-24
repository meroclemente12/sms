# CLI

Admin commands live in `backend/app/cli.py`:

```bash
uv run python -m app.cli <command> ...        # local
python -m app.cli <command> ...               # inside the Docker image / Render Shell
```

They sign in as the database owner: `OWNER_DATABASE_URL`, or `DATABASE_URL` when that is empty.

## `clean-uploads`

Deletes photo uploads that were started more than a day ago but never finished (or
whose file was refused), with their files. Safe to run any time.

```bash
python -m app.cli clean-uploads
```

## `create-tenant`

Creates a spa, its default booking channels (Phone call, Email, Walk-in) and its
first admin.

```bash
python -m app.cli create-tenant --name "Banahaw Heals" --slug banahaw \
    --admin-email owner@example.com --admin-name "Owner"
```

| Option | Required | Meaning |
| --- | --- | --- |
| `--name` | yes | Spa name |
| `--slug` | yes | Spa code typed at sign-in: 3 to 63 lowercase letters, digits or hyphens, unique |
| `--admin-email` | yes | First admin's email |
| `--admin-name` | no | Default `Admin` |

The password is asked for interactively, or read from `ADMIN_PASSWORD` (8+ characters).
Branches, rooms, services and staff are then added in Setup.

## `seed-demo`

Loads the demo spa (code `banahaw`) with one branch, rooms, a sample menu, six
therapists, two weeks of shifts and some bookings. Does nothing if it already exists.
Password: `DEMO_PASSWORD` or `banahaw-demo`. Users: `owner@`, `manager@`, `desk@`,
`accounts@banahaw.ph`. Docker runs it automatically when `SEED_DEMO=true`. **Never run it
in production.**

## `import-menu`

Loads a branch's printed price list (`backend/app/menus.py`).

```bash
python -m app.cli import-menu --spa banahaw --branch "The Rise" [--menu the-rise] [--all-therapists-can-do]
```

| Option | Meaning |
| --- | --- |
| `--spa` | Spa code |
| `--branch` | Branch name (case-insensitive); must exist already |
| `--menu` | Which menu in `MENUS` (default and only one so far: `the-rise`) |
| `--all-therapists-can-do` | Give every therapist at the branch the skill for every imported service |

What it does:

- Each menu item becomes a service with one variant (`75 min`). An item with member and
  non-member prices gets the member price as the variant's member price (see
  [[Memberships]]). Migration 0015 merged the older `Member · 75 min` / `Non-member ·
  75 min` pairs the same way.
- Packages are services in a `... package` category with their own length and price.
- Prices are set as this branch's prices. A service it creates is hidden at the spa's
  other branches.
- Running it again updates prices and lengths instead of duplicating.
- Commission comes from the default by length (see [[Therapist Pay]]). Items whose length
  has no default are listed at the end ("Set the therapist commission in Setup"). For
  The Rise these are Packages 3, 4, 5 and 7.

To add another branch's menu, add a list of `MenuItem` to `MENUS` in `menus.py` under a
new key and add a test in `tests/test_menus.py`.
