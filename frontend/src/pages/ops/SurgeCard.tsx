import { Gauge } from "lucide-react";
import { Badge, Card, ErrorNote, Spinner } from "../../components/ui";
import { cx } from "../../lib/cx";
import type { Surge } from "../../lib/types";

const GAUGE_MAX = 3; // demand/supply ratio shown at the right end of the bar
const DEFAULT_SURGE_THRESHOLD = 1.5; // until GET /api/ops/config answers

/** Demand vs supply around the city centre (GET /api/ops/surge). */
export function SurgeCard({
  surge,
  error,
  areaName,
  threshold = DEFAULT_SURGE_THRESHOLD,
}: {
  surge: Surge | null;
  error: unknown;
  areaName: string;
  /** The server's SURGE_THRESHOLD (from /api/ops/config). */
  threshold?: number;
}) {
  const high = surge?.level === "high";
  const fill = surge ? Math.min(1, surge.factor / GAUGE_MAX) : 0;

  return (
    <Card
      title="Surge"
      subtitle={surge ? `Within ${surge.radius_km} km of ${areaName}` : areaName}
      icon={Gauge}
      actions={surge && <Badge tone={high ? "red" : "green"}>{high ? "High demand" : "Normal"}</Badge>}
    >
      {!surge ? (
        error ? (
          <ErrorNote error={error} />
        ) : (
          <div className="flex justify-center py-6">
            <Spinner />
          </div>
        )
      ) : (
        <>
          <div className="flex items-baseline gap-2">
            <span className="text-3xl font-semibold tracking-tight text-slate-900 tabular-nums">{surge.factor.toFixed(2)}×</span>
            <span className="text-xs text-slate-500">orders waiting per free rider</span>
          </div>

          <div className="relative mt-3" aria-hidden="true">
            <div className="h-2 overflow-hidden rounded-full bg-slate-100">
              <div
                className={cx("h-full rounded-full transition-all duration-700", high ? "bg-rose-500" : "bg-emerald-500")}
                style={{ width: `${fill * 100}%` }}
              />
            </div>
            <div className="absolute -top-1 h-4 w-px bg-slate-400" style={{ left: `${(threshold / GAUGE_MAX) * 100}%` }} />
          </div>
          <div className="relative mt-1 flex justify-between text-[11px] text-slate-500">
            <span>0</span>
            <span className="absolute -translate-x-1/2" style={{ left: `${(threshold / GAUGE_MAX) * 100}%` }}>
              surge {threshold}×
            </span>
            <span>{GAUGE_MAX}×</span>
          </div>

          <dl className="mt-4 grid grid-cols-2 gap-2 text-center">
            <div className="rounded-lg bg-slate-50 px-2 py-2">
              <dt className="text-[11px] font-medium text-slate-500">Waiting orders</dt>
              <dd className="mt-0.5 text-lg font-semibold text-slate-900 tabular-nums">{surge.waiting_orders}</dd>
            </div>
            <div className="rounded-lg bg-slate-50 px-2 py-2">
              <dt className="text-[11px] font-medium text-slate-500">Free riders</dt>
              <dd className="mt-0.5 text-lg font-semibold text-slate-900 tabular-nums">{surge.available_riders}</dd>
            </div>
          </dl>
          <p className="mt-3 text-xs leading-relaxed text-slate-500">
            In surge, dispatch widens the search radius and prefers riders who can batch a second order on the same route.
          </p>
        </>
      )}
    </Card>
  );
}
