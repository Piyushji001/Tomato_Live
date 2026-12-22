import { CheckCircle2, Hourglass } from "lucide-react";
import { useState } from "react";
import { Badge, Card, EmptyState, ErrorNote, Spinner, StatusBadge } from "../../components/ui";
import { api } from "../../lib/api";
import { cx } from "../../lib/cx";
import type { Tone } from "../../lib/format";
import { shortId } from "../../lib/format";
import { usePolling } from "../../lib/hooks";
import type { Delay } from "../../lib/types";

// Severity colour per delay code (codes come from the rule-based classifier in app/support/delay.py).
const CODE_TONE: Record<string, Tone> = {
  ON_TRACK: "green",
  DELIVERED_ON_TIME: "green",
  AWAITING_PAYMENT: "amber",
  RESTAURANT_ACCEPTANCE_DELAY: "amber",
  KITCHEN_PREP_DELAY: "amber",
  RIDER_DELAYED_TO_RESTAURANT: "violet",
  DELIVERY_IN_TRANSIT_DELAY: "violet",
  NO_RIDER_AVAILABLE: "red",
  RIDERS_DECLINING_OFFERS: "red",
  RIDER_OFFLINE: "red",
  DELIVERED_LATE: "red",
  CANCELLED: "slate",
};

function toneFor(delay: Pick<Delay, "code" | "is_late">): Tone {
  return CODE_TONE[delay.code] ?? (delay.is_late ? "red" : "slate");
}

function humanise(code: string): string {
  return code.charAt(0) + code.slice(1).toLowerCase().replace(/_/g, " ");
}

/** Why orders are late, classified by deterministic rules (GET /api/ops/delays). */
export function DelaysCard({ token, onSelectOrder }: { token: string; onSelectOrder: (orderId: string) => void }) {
  const [onlyLate, setOnlyLate] = useState(true);
  const { data, error, loading } = usePolling(() => api.ops.delays(token, onlyLate), 5000, `${token}:${onlyLate}`);

  const labels = new Map((data?.orders ?? []).map((row) => [row.delay.code, row.delay.label]));
  const summary = Object.entries(data?.summary ?? {}).sort((a, b) => b[1] - a[1]);

  const toggle = (
    <div role="group" aria-label="Which orders to show" className="inline-flex rounded-lg bg-slate-100 p-0.5 text-xs font-medium">
      {[
        { value: true, label: "Late only" },
        { value: false, label: "All open" },
      ].map((option) => (
        <button
          key={option.label}
          type="button"
          aria-pressed={onlyLate === option.value}
          onClick={() => setOnlyLate(option.value)}
          className={cx(
            "rounded-md px-2.5 py-1 transition-colors",
            onlyLate === option.value ? "bg-white text-slate-900 shadow-sm" : "text-slate-500 hover:text-slate-800",
          )}
        >
          {option.label}
        </button>
      ))}
    </div>
  );

  return (
    <Card
      title="Delay reasons"
      subtitle="Rule-based classification of open and recently delivered orders"
      icon={Hourglass}
      actions={toggle}
      bodyClassName="p-0"
    >
      {loading && !data ? (
        <div className="flex justify-center py-10">
          <Spinner />
        </div>
      ) : error && !data ? (
        <div className="p-5">
          <ErrorNote error={error} />
        </div>
      ) : !data || data.orders.length === 0 ? (
        <EmptyState
          icon={CheckCircle2}
          title={onlyLate ? "No late orders" : "No open orders"}
          description={onlyLate ? "Every open order is on track." : "Orders appear here while they are being prepared or delivered."}
        />
      ) : (
        <>
          {summary.length > 0 && (
            <div className="flex flex-wrap gap-2 border-b border-slate-100 px-5 py-3">
              {summary.map(([code, count]) => (
                <Badge key={code} tone={toneFor({ code, is_late: true })}>
                  {labels.get(code) ?? humanise(code)}
                  <span className="font-semibold tabular-nums">{count}</span>
                </Badge>
              ))}
            </div>
          )}
          <div className="hidden grid-cols-[7rem_7rem_minmax(0,1fr)_5.5rem] gap-4 border-b border-slate-100 bg-slate-50/60 px-5 py-2 text-[11px] font-medium tracking-wide text-slate-500 uppercase md:grid">
            <span>Order</span>
            <span>Status</span>
            <span>Reason and evidence</span>
            <span className="text-right">Late by</span>
          </div>
          <ul className="max-h-[420px] divide-y divide-slate-100 overflow-y-auto">
            {data.orders.map((row) => (
              <li
                key={row.order_id}
                className="grid grid-cols-2 items-center gap-x-4 gap-y-2 px-5 py-3 text-sm md:grid-cols-[7rem_7rem_minmax(0,1fr)_5.5rem]"
              >
                <button
                  type="button"
                  onClick={() => onSelectOrder(row.order_id)}
                  className="justify-self-start font-mono text-xs font-medium text-brand-600 hover:underline"
                  aria-label={`Explain dispatch for order ${shortId(row.order_id)}`}
                >
                  #{shortId(row.order_id)}
                </button>
                <span className="justify-self-end md:justify-self-start">
                  <StatusBadge status={row.status} />
                </span>
                <span className="col-span-2 min-w-0 md:col-span-1">
                  <Badge tone={toneFor(row.delay)} className="max-w-full">
                    <span className="truncate">{row.delay.label}</span>
                  </Badge>
                  <span className="mt-1 block truncate text-xs text-slate-500" title={row.delay.evidence.join("\n")}>
                    {row.delay.evidence[0] ?? "-"}
                  </span>
                </span>
                <span
                  className={cx(
                    "col-span-2 justify-self-end text-xs font-medium tabular-nums md:col-span-1",
                    row.delay.is_late ? "text-rose-600" : "hidden text-slate-500 md:block",
                  )}
                >
                  {row.delay.is_late && row.delay.minutes_late != null ? `+${row.delay.minutes_late.toFixed(1)} min` : "on time"}
                </span>
              </li>
            ))}
          </ul>
        </>
      )}
    </Card>
  );
}
