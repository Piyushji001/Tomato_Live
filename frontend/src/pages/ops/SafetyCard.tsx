import { CheckCircle2, ShieldAlert, ShieldCheck, XCircle } from "lucide-react";
import { Card, ErrorNote, Spinner } from "../../components/ui";
import { cx } from "../../lib/cx";
import type { Invariants } from "../../lib/types";

// The SQL checks behind GET /api/ops/invariants, in the order they are shown.
const CHECKS: { key: string; label: string }[] = [
  { key: "orders_with_multiple_accepted_offers", label: "No order accepted by two riders" },
  { key: "orders_rider_differs_from_accepted_offer", label: "Order rider matches the accepted offer" },
  { key: "orders_with_multiple_pending_offers", label: "At most one live offer per order" },
  { key: "riders_over_capacity", label: "No rider over capacity" },
  { key: "riders_slot_bookkeeping_drift", label: "Capacity bookkeeping is exact" },
];

/** Live proof of the brief's core promise: zero double assignment, never over capacity. */
export function SafetyCard({ invariants, error }: { invariants: Invariants | null; error: unknown }) {
  const count = (key: string) => invariants?.violations[key]?.length ?? 0;
  const doubleAssignments = count("orders_with_multiple_accepted_offers") + count("orders_rider_differs_from_accepted_offer");
  const overCapacity = count("riders_over_capacity");
  const ok = invariants?.ok ?? false;

  return (
    <Card title="Dispatch safety" subtitle="Checked straight against Postgres every 5 seconds" icon={ok ? ShieldCheck : ShieldAlert}>
      {!invariants ? (
        error ? (
          <ErrorNote error={error} />
        ) : (
          <div className="flex justify-center py-6">
            <Spinner />
          </div>
        )
      ) : (
        <>
          <div
            className={cx(
              "flex items-center gap-3 rounded-lg px-4 py-3 ring-1 ring-inset",
              ok ? "bg-emerald-50 ring-emerald-200" : "bg-rose-50 ring-rose-200",
            )}
          >
            {ok ? <ShieldCheck className="size-8 shrink-0 text-emerald-600" /> : <ShieldAlert className="size-8 shrink-0 text-rose-600" />}
            <div className="min-w-0">
              <p className={cx("text-sm font-semibold", ok ? "text-emerald-800" : "text-rose-800")}>
                {ok ? "All invariants hold" : "Invariant violated"}
              </p>
              <p className={cx("text-xs tabular-nums", ok ? "text-emerald-700" : "text-rose-700")}>
                {doubleAssignments} double assignments · {overCapacity} riders over capacity
              </p>
            </div>
          </div>

          <dl className="mt-4 grid grid-cols-3 gap-2 text-center">
            {(["orders", "assigned", "delivered"] as const).map((key) => (
              <div key={key} className="rounded-lg bg-slate-50 px-2 py-2">
                <dt className="text-[11px] font-medium text-slate-500 capitalize">{key}</dt>
                <dd className="mt-0.5 text-lg font-semibold text-slate-900 tabular-nums">{invariants.totals[key] ?? 0}</dd>
              </div>
            ))}
          </dl>

          <ul className="mt-4 space-y-2">
            {CHECKS.map((check) => {
              const violations = count(check.key);
              return (
                <li key={check.key} className="flex items-center justify-between gap-3 text-sm">
                  <span className="flex min-w-0 items-center gap-2 text-slate-700">
                    {violations === 0 ? (
                      <CheckCircle2 className="size-4 shrink-0 text-emerald-500" aria-label="passing" />
                    ) : (
                      <XCircle className="size-4 shrink-0 text-rose-500" aria-label="failing" />
                    )}
                    <span className="truncate">{check.label}</span>
                  </span>
                  <span className={cx("text-xs font-medium tabular-nums", violations ? "text-rose-600" : "text-slate-500")}>
                    {violations}
                  </span>
                </li>
              );
            })}
          </ul>
        </>
      )}
    </Card>
  );
}
