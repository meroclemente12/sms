# Frontend

`frontend/` is a React 19 + TypeScript single-page app built with Vite 6, routed with
React Router 6. No UI framework or state library: plain components, hooks and CSS
(`src/App.css`), light and dark themes.

## Structure

| Path | What |
| --- | --- |
| `src/main.tsx` | Entry point |
| `src/App.tsx` | Routes, chosen by role |
| `src/Layout.tsx` | Sidebar navigation (hidden state remembered in `localStorage`), branch picker, sign-out |
| `src/auth.tsx` | `AuthProvider` / `useAuth()`: current user, selected branch, role flags (`isAdmin`, `canManage`, `isAccountant`, `canCheckPayments`, `canDoAccounts`) |
| `src/api.ts` | `api<T>(path, init)` fetch wrapper, token storage, every request/response type, label maps |
| `src/time.ts` | Branch-timezone and business-day helpers (`todayIn`, `businessToday`, `businessDayOf`, `isoAt`, ...) |
| `src/components/ui.tsx` | Shared UI pieces |
| `src/components/hooks.ts` | `useLoad` (load data with loading/error state), `useAction` (run a mutation with busy/error state) |
| `src/pages/` | Top-level screens |
| `src/pages/setup/` | Setup screens |
| `src/desk/` | Booking pieces: `NewBooking`, `SlotPicker`, `ClientPicker`, `BookingDrawer` (booking panel), `Payments` (check-out lines) |
| `src/accounting/` | Accounting pieces: `Entries`, `Forms`, `Due`, `Payouts`, `every.ts` (recurrence text) |

## Routes

| Path | Screen | Who |
| --- | --- | --- |
| `/` | Day board (`Board.tsx`) | everyone except accountant (who lands on `/payments`) |
| `/clients`, `/clients/:id` | Clients | desk roles |
| `/petty-cash` | Petty cash | desk roles |
| `/payments` | Payment checks | accountant, manager, admin |
| `/pay` | Therapist pay | accountant, manager, admin |
| `/accounting` | Accounts and entries | accountant, admin |
| `/accounting/recurring` | Recurring and Due | accountant, admin |
| `/accounting/allocations` | Allocations | accountant, admin |
| `/accounting/dashboard` | Dashboard | accountant, admin |
| `/setup/branches`, `/services`, `/therapists`, `/schedule`, `/channels`, `/discount-codes`, `/pay` | Setup | manager, admin |
| `/setup/staff`, `/setup/accounts` | Staff accounts, fund accounts | admin |

Menus and routes are hidden by role, but the API enforces every rule; see
[[Multi-tenancy and Security]].

## API client

- `API_URL` comes from `import.meta.env.VITE_API_URL` (default `http://localhost:8000`).
- `api()` adds the bearer token, sends `json` bodies, and turns `{"detail": ...}` into an
  `ApiError(status, message)` whose message can be shown as is.
- On 401 it calls the unauthorized handler, which signs the user out.
- The token lives in `localStorage` under `banahaw.token`; storage errors are ignored
  (private mode just means no session after reload).
- Types in `api.ts` mirror the backend's Pydantic models by hand. When you change a
  response model, update the type too.

## Day board

`src/pages/Board.tsx`: one column per therapist (or per bed), bookings coloured by
status, hatched off-shift time, clock-in switches. Click an empty time to book, drag to
move, click to open the booking panel. Each guest of a Couple or Multiple booking is dragged
on its own (new time and/or therapist or bed); the other guests stay where they are. Refreshes every 20 seconds (`REFRESH_MS`).

Keyboard shortcuts (ignored while typing, with modifier keys, or while a dialog is open):

| Key | Action |
| --- | --- |
| `A` / `M` / `F` | All / male / female therapists |
| `T` / `B` | Therapist lanes / bed lanes |
| `N` | New booking |
| `W` | Walk-in |

## Build and hosting

- `npm run dev`: dev server on port 5173.
- `npm run build`: `tsc -b` type-check, then `vite build` to `dist/`. On Cloudflare
  Pages (`CF_PAGES=1`) the build fails if `VITE_API_URL` is missing (`vite.config.ts`).
- `npx eslint .`: lint.
- Docker (`frontend/Dockerfile`): builds with `VITE_API_URL` as a build arg and serves
  `dist/` with nginx (`nginx.conf`: SPA fallback to `index.html`, long cache for
  `/assets/`).
- Cloudflare Pages: `public/_headers` sets security headers and asset caching.
