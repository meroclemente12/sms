# Banahaw Reservations: technical documentation

Banahaw Reservations is the front desk and back office system for Banahaw Heals Spa. It
is built as a **multi-tenant SaaS**: each spa business is a tenant, each tenant has many
branches, and PostgreSQL row-level security keeps tenants' data apart.

What it does today:

- **Reservations**: day board, new bookings, walk-ins, couples and group bookings,
  therapist or gender requests, drag to reschedule, full booking history.
- **Payments**: split payments at check-out, cashless payments checked by an accountant.
- **Discount codes**: percent or fixed, with dates, limits and branch/service scope.
- **Therapist pay**: commission per service, clock in/out and daily allowance, weekly
  quota bonus.
- **Accounting**: fund accounts, ledger, petty cash, transfers, recurring bills,
  allocations (money set aside), salary payouts, dashboard.
- **Receipt photos** on payments, petty cash and bills (Cloudflare R2), also offline.
- **Business day per branch**, for branches open past midnight.
- **Menu import** from the printed branch price lists.

## Pages

| Page | What it covers |
| --- | --- |
| [[Architecture]] | The parts, how a request flows, where code lives |
| [[Local Development]] | Running everything in Docker, or backend and frontend separately |
| [[Configuration]] | Environment variables |
| [[Deployment]] | Neon + Render + Cloudflare Pages, backups, releasing |
| [[Data Model]] | Every table and how they relate |
| [[Multi-tenancy and Security]] | Tenants, row-level security, the app role, sign-in, roles |
| [[Bookings and Scheduling]] | Availability engine, double-booking guards, status lifecycle |
| [[Add-ons]] | Extras on a guest's service: longer booking, own commission |
| [[Business Day]] | How dates work for branches open past midnight |
| [[Payments and Discounts]] | Check-out payments, the accountant's check, discount codes |
| [[Therapist Pay]] | Commission, allowance, quota bonus |
| [[Accounting]] | Accounts, ledger, petty cash, recurring, allocations, payouts, dashboard |
| [[Attachments]] | Receipt photos and PDFs on payments and ledger entries, R2 storage, offline queue |
| [[API Reference]] | Every endpoint and who may call it |
| [[Frontend]] | React app structure, routes, API client |
| [[Database Migrations]] | Alembic, the migration list, writing a new one |
| [[CLI]] | `create-tenant`, `seed-demo`, `import-menu` |
| [[Testing and CI]] | Running the tests, GitHub Actions |

## Stack at a glance

| Layer | Technology | Hosted on |
| --- | --- | --- |
| Web app | React 19 + TypeScript, Vite, React Router 6 | Cloudflare Pages |
| API | Python 3.12, FastAPI, SQLAlchemy 2, Pydantic Settings, Argon2, PyJWT | Render (Docker, Singapore) |
| Database | PostgreSQL 16 (`btree_gist`, exclusion constraints, RLS) | Neon (AWS Singapore) |
| Migrations | Alembic | run by the API container at start |
| CI / backups | GitHub Actions | GitHub |

Repository: <https://github.com/meroclemente12/sms>. The `README.md` and
`docs/deploy.md` in the repository are the short versions of these pages.
