import { Gauge, Layers, ShieldHalf, Sparkles, type LucideIcon } from "lucide-react";
import type { ReactNode } from "react";
import { Badge, Card, ErrorNote, Spinner } from "../../components/ui";
import type { DispatchOffer, OpsConfig, Surge } from "../../lib/types";

function Feature({
  icon: Icon,
  title,
  enabled,
  children,
  live,
}: {
  icon: LucideIcon;
  title: string;
  enabled: boolean;
  children: ReactNode;
  live: ReactNode;
}) {
  return (
    <div className="flex flex-col rounded-xl border border-slate-200/80 p-4">
      <div className="flex items-center justify-between gap-2">
        <span className="flex items-center gap-2 text-sm font-semibold text-slate-900">
          <span className="rounded-lg bg-brand-50 p-1.5 text-brand-600 ring-1 ring-brand-100 ring-inset">
            <Icon className="size-4" />
          </span>
          {title}
        </span>
        <Badge tone={enabled ? "green" : "slate"} dot>
          {enabled ? "On" : "Off"}
        </Badge>
      </div>
      <p className="mt-3 flex-1 text-xs leading-relaxed text-slate-500">{children}</p>
      <div className="mt-3 rounded-lg bg-slate-50 px-3 py-2 text-xs text-slate-700">{live}</div>
    </div>
  );
}

/** The brief's bonus features, live: their switches, parameters and what they are doing right now. */
export function BonusFeaturesCard({
  config,
  error,
  surge,
  offers,
}: {
  config: OpsConfig | null;
  error: unknown;
  surge: Surge | null;
  offers: DispatchOffer[] | null;
}) {
  if (!config) {
    return (
      <Card title="Bonus features live" icon={Sparkles}>
        {error ? (
          <ErrorNote error={error} />
        ) : (
          <div className="flex justify-center py-6">
            <Spinner />
          </div>
        )}
      </Card>
    );
  }

  const { batching, surge: surgeCfg, rate_limits_per_minute: limits, dispatch, eta_model: eta } = config;
  const batched = offers?.filter((o) => o.batched_with).length ?? 0;
  const perMinute = (n: number) => `${n.toLocaleString()}/min`;

  const settings: [string, string][] = [
    ["Offer window", `${dispatch.offer_timeout_seconds}s`],
    ["Search radius", `${dispatch.radius_km} → ${dispatch.max_radius_km} km`],
    ["Offline after", `${dispatch.rider_offline_after_seconds}s silent`],
    ["Rider capacity", `${dispatch.default_rider_capacity} orders`],
    ["ETA model", `${eta.rider_speed_kmph} km/h × ${eta.road_factor} road factor`],
    ["AI support", config.ai_support_provider],
  ];

  return (
    <Card title="Bonus features live" subtitle="Configured on the server (GET /api/ops/config), working on this deployment" icon={Sparkles}>
      <div className="grid grid-cols-1 gap-4 md:grid-cols-3">
        <Feature
          icon={Layers}
          title="Batching"
          enabled={batching.enabled}
          live={
            <>
              <span className="font-semibold tabular-nums">{batched}</span> of the last {offers?.length ?? 0} offers batched a second order
            </>
          }
        >
          Two orders on one route to one rider: a rider holding an order from a restaurant within {batching.max_pickup_gap_km} km gets a{" "}
          {batching.bonus_km} km score bonus if the extra detour is at most {batching.max_detour_km} km.
        </Feature>
        <Feature
          icon={Gauge}
          title="Surge-aware assignment"
          enabled={surgeCfg.enabled}
          live={
            surge ? (
              <>
                Now <span className="font-semibold tabular-nums">{surge.factor.toFixed(2)}×</span> ({surge.waiting_orders} waiting /{" "}
                {surge.available_riders} free) · {surge.level === "high" ? "surge active" : "normal"}
              </>
            ) : (
              "Create a demo city to see live demand"
            )
          }
        >
          When waiting orders per free rider reach {surgeCfg.threshold}×, dispatch widens the radius from {dispatch.radius_km} to{" "}
          {dispatch.max_radius_km} km and doubles the batching bonus.
        </Feature>
        <Feature
          icon={ShieldHalf}
          title="Rate limiting"
          enabled={limits.enabled}
          live={
            <>
              API {perMinute(limits.api)} · pings {perMinute(limits.location_pings)} · auth {perMinute(limits.auth)}
            </>
          }
        >
          Fixed window in Redis per user (or IP). Every response carries <code className="text-[11px]">X-RateLimit-*</code> headers; over
          the limit returns 429 with Retry-After.
        </Feature>
      </div>

      <dl className="mt-4 grid grid-cols-2 gap-x-6 gap-y-1.5 border-t border-slate-100 pt-4 text-xs sm:grid-cols-3">
        {settings.map(([label, value]) => (
          <div key={label} className="flex justify-between gap-3">
            <dt className="text-slate-500">{label}</dt>
            <dd className="truncate text-right font-medium text-slate-800">{value}</dd>
          </div>
        ))}
      </dl>
    </Card>
  );
}
