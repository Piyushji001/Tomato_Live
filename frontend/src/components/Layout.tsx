import { Bike, BookOpen, ChefHat, LayoutDashboard, MapPinned, ShoppingBag, UserRound, type LucideIcon } from "lucide-react";
import { Suspense, type ReactNode } from "react";
import { NavLink, Outlet } from "react-router";
import { api } from "../lib/api";
import { usePolling } from "../lib/hooks";
import { useSession } from "../lib/session";
import { cx } from "../lib/cx";
import { ButtonLink, EmptyState, LiveDot, Select, Spinner } from "./ui";

const NAV: { to: string; label: string; icon: LucideIcon; end?: boolean }[] = [
  { to: "/", label: "Overview", icon: MapPinned, end: true },
  { to: "/customer", label: "Order food", icon: ShoppingBag },
  { to: "/restaurant", label: "Restaurant", icon: ChefHat },
  { to: "/rider", label: "Rider app", icon: Bike },
  { to: "/ops", label: "Ops dashboard", icon: LayoutDashboard },
  { to: "/login", label: "Accounts", icon: UserRound },
];

function Logo({ compact }: { compact?: boolean }) {
  return (
    <div className="flex items-center gap-2.5">
      <span className="flex size-8 items-center justify-center rounded-lg bg-brand-500 shadow-sm">
        <svg viewBox="0 0 64 64" className="size-5" aria-hidden>
          <circle cx="32" cy="36" r="20" fill="white" />
          <path d="M32 14c-4 0-7 2-8 6 3-1 5-1 8 1 3-2 5-2 8-1-1-4-4-6-8-6z" fill="#22A06B" />
        </svg>
      </span>
      {!compact && (
        <div className="leading-tight">
          <div className="text-sm font-semibold text-slate-900">Tomato Live</div>
          <div className="text-[11px] text-slate-500">Dispatch &amp; live tracking</div>
        </div>
      )}
    </div>
  );
}

function HealthIndicator() {
  const { data, error } = usePolling(() => api.health(), 15000);
  const ok = !error && data?.status === "ok";
  return <LiveDot live={ok} label={ok ? "All systems normal" : error ? "API unreachable" : "Checking..."} />;
}

export function Layout() {
  const { city } = useSession();
  return (
    <div className="flex min-h-full">
      <aside className="sticky top-0 hidden h-screen w-64 shrink-0 flex-col border-r border-slate-200 bg-white lg:flex">
        <div className="px-5 py-5">
          <Logo />
        </div>
        <nav aria-label="Main" className="flex-1 space-y-0.5 px-3">
          {NAV.map((item) => (
            <NavLink
              key={item.to}
              to={item.to}
              end={item.end}
              className={({ isActive }) =>
                cx(
                  "flex items-center gap-3 rounded-lg px-3 py-2 text-sm font-medium transition-colors",
                  isActive ? "bg-brand-50 text-brand-700" : "text-slate-600 hover:bg-slate-50 hover:text-slate-900",
                )
              }
            >
              <item.icon className="size-4" aria-hidden />
              {item.label}
            </NavLink>
          ))}
        </nav>
        <div className="space-y-3 border-t border-slate-100 p-4">
          {city && (
            <div className="rounded-lg bg-slate-50 p-3">
              <div className="text-xs font-semibold text-slate-900">{city.name}</div>
              <div className="mt-0.5 text-[11px] text-slate-500">
                {city.riders.length} riders · {city.restaurants.length} restaurants · {city.customers.length} customers
              </div>
            </div>
          )}
          <a
            href="/docs"
            target="_blank"
            rel="noreferrer"
            className="flex items-center gap-2 text-xs font-medium text-slate-500 hover:text-slate-900"
          >
            <BookOpen className="size-3.5" /> API documentation
          </a>
          <HealthIndicator />
        </div>
      </aside>

      <div className="flex min-w-0 flex-1 flex-col">
        <nav
          aria-label="Main"
          className="sticky top-0 z-[1000] flex items-center gap-3 overflow-x-auto border-b border-slate-200 bg-white/90 px-4 py-2.5 backdrop-blur lg:hidden"
        >
          <Logo compact />
          {NAV.map((item) => (
            <NavLink
              key={item.to}
              to={item.to}
              end={item.end}
              className={({ isActive }) =>
                cx(
                  "flex shrink-0 items-center gap-1.5 rounded-md px-2.5 py-1.5 text-xs font-medium",
                  isActive ? "bg-brand-50 text-brand-700" : "text-slate-600",
                )
              }
            >
              <item.icon className="size-3.5" aria-hidden />
              {item.label}
            </NavLink>
          ))}
          <a
            href="/docs"
            target="_blank"
            rel="noreferrer"
            className="flex shrink-0 items-center gap-1.5 rounded-md px-2.5 py-1.5 text-xs font-medium text-slate-600"
          >
            <BookOpen className="size-3.5" aria-hidden /> API docs
          </a>
        </nav>
        <main className="mx-auto w-full max-w-7xl flex-1 px-4 py-6 sm:px-6 lg:px-8 lg:py-8">
          <Suspense
            fallback={
              <div className="flex justify-center py-24" role="status" aria-label="Loading">
                <Spinner className="size-6" />
              </div>
            }
          >
            <Outlet />
          </Suspense>
        </main>
      </div>
    </div>
  );
}

/** Dropdown to switch which customer / restaurant / rider you are acting as (demo city + signed-in accounts). */
export function ActorSwitcher({ role, label }: { role: "customer" | "restaurant" | "rider"; label?: string }) {
  const { actorsFor, current, select } = useSession();
  const list = actorsFor(role);
  const actor = current(role);
  if (!list.length) return null;
  const id = `actor-${role}`;
  return (
    <div className="flex items-center gap-2">
      {label && (
        <label htmlFor={id} className="text-xs font-medium whitespace-nowrap text-slate-500">
          {label}
        </label>
      )}
      <Select id={id} value={actor?.id ?? ""} onChange={(e) => select(role, e.target.value)} className="min-w-48">
        {list.map((a) => (
          <option key={a.id} value={a.id}>
            {a.name}
          </option>
        ))}
      </Select>
    </div>
  );
}

const ROLE_NOUN = { customer: "customer", restaurant: "restaurant", rider: "rider" } as const;

/** Role screens need someone to act as: a signed-in account, or the demo city (demo mode). */
export function NeedsActor({ role, children }: { role: "customer" | "restaurant" | "rider"; children: ReactNode }) {
  const { actorsFor } = useSession();
  if (actorsFor(role).length) return <>{children}</>;
  return (
    <div className="rounded-xl border border-dashed border-slate-300 bg-white">
      <EmptyState
        icon={MapPinned}
        title={`Sign in as a ${ROLE_NOUN[role]}`}
        description="Sign in or create an account, or spin up a demo city with ready-made accounts (demo mode, needs EVAL_ENABLED on the server)."
        action={
          <div className="flex flex-wrap justify-center gap-2">
            <ButtonLink to={`/login?role=${role}`} variant="primary">
              Sign in / Register
            </ButtonLink>
            <ButtonLink to="/">Create a demo city</ButtonLink>
          </div>
        }
      />
    </div>
  );
}
