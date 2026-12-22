# Tomato Live - web app

React 19 + TypeScript + Vite + Tailwind CSS v4, with Leaflet for maps. It talks only to the public API, the
same endpoints the evaluators test, and is served by the FastAPI backend from the same origin in production:
UI at `/`, API at `/api`, docs at `/docs`.

## Screens

| Route | For | What it shows |
|---|---|---|
| `/` | everyone | Create a demo city (`POST /api/eval/actors`), city map, ops sign-in |
| `/login` | everyone | Sign in / register real customer, restaurant and rider accounts (no demo mode needed) |
| `/customer` | customer | Restaurants and menus, cart, checkout with an `Idempotency-Key`, order history |
| `/orders/:id` | customer | Live tracking over SSE: rider on the map, live ETA, progress, payment, AI support chat |
| `/restaurant` | restaurant | Order board (new -> preparing -> ready -> out for delivery), menu editor, optional auto-cook |
| `/rider` | rider | Online status, 30s offers with countdown, active deliveries, autopilot driving |
| `/ops` | admin | KPIs, live rider map, dispatch safety checks, delay reasons, surge, city autopilot |

## Develop

```bash
npm install
API_TARGET=http://127.0.0.1:8000 npm run dev    # Vite on :5173, proxies /api, /docs, /health to the backend
npm run check                                    # tsc + eslint (zero warnings) + prettier + unit tests
npm test                                         # unit tests only (vitest)
npm run build                                    # -> dist/, served by FastAPI (app/main.py)
```

## Structure

```
src/
  lib/            no JSX except providers
    api.ts          typed API client; every error becomes ApiError(code, message) from the error envelope
    types.ts        TypeScript mirrors of the backend JSON
    session.ts      demo-city/admin session model + useSession()   (SessionProvider.tsx persists it)
    hooks.ts        usePolling, useNow, useOrderTracking (SSE)
    autopilot.ts    RiderBot / RestaurantBot / FleetSimulator - drive the demo through the real API
    format.ts       money, times, ETA text, status labels and colours
    geo.ts, cx.ts, toast.ts
  components/     shared UI (ui.tsx primitives, MapView, OrderStepper, Layout, AdminLogin, ToastProvider)
  pages/          one folder per screen
```

## Conventions

* Only shared primitives from `components/ui.tsx` for buttons, cards, badges, inputs. Status colours come from
  `STATUS_META` / `PAYMENT_META` so an order looks the same on every screen.
* Every async action shows a loading state and reports failures (`ErrorNote` inline or `useToast()`).
  Every list has an empty state.
* No `any`, no lint suppressions, no unused code. `npm run check` must pass.
* Live data: SSE for order tracking (`useOrderTracking`), polling (`usePolling`) elsewhere.

## Accounts, demo mode and tokens

* **Real accounts** (`/login`) use `/api/auth/register` and `/api/auth/login`, so every screen works with
  `EVAL_ENABLED=false`. **Demo mode** (Overview -> "Create a demo city") needs `EVAL_ENABLED=true`.
* JWTs are kept in `localStorage` so one browser can act as several people at once. That is a deliberate choice for a
  demo console; a public consumer app should use short-lived tokens in `HttpOnly` cookies.
* `EventSource` cannot send headers, so the tracking stream takes the JWT as `?token=`. Avoid logging query strings at
  the proxy.
