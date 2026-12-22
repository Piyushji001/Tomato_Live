import { Layers, Radar } from "lucide-react";
import { Badge, Card, EmptyState, ErrorNote, Spinner } from "../../components/ui";
import { km, relativeTime, shortId } from "../../lib/format";
import { useNow } from "../../lib/hooks";
import type { DispatchOffer } from "../../lib/types";
import { OFFER_META, offerOutcome } from "./dispatchMeta";

/** Newest dispatch offers (GET /api/ops/dispatches): who was asked, how far away, and what happened. */
export function DispatchFeedCard({
  offers,
  error,
  timeoutSeconds,
  riderName,
  onSelectOrder,
}: {
  offers: DispatchOffer[] | null;
  error: unknown;
  timeoutSeconds: number | undefined;
  riderName: (id: string) => string;
  onSelectOrder: (orderId: string) => void;
}) {
  const now = useNow(1000);

  return (
    <Card
      title="Live dispatch feed"
      subtitle="Every offer the dispatcher makes. Click an order to see why that rider was chosen."
      icon={Radar}
      bodyClassName="p-0"
    >
      {!offers ? (
        error ? (
          <div className="p-5">
            <ErrorNote error={error} />
          </div>
        ) : (
          <div className="flex justify-center py-10">
            <Spinner />
          </div>
        )
      ) : offers.length === 0 ? (
        <EmptyState icon={Radar} title="No offers yet" description="Offers appear here the moment an order is marked ready." />
      ) : (
        <ul className="max-h-[360px] divide-y divide-slate-100 overflow-y-auto">
          {offers.map((offer) => {
            const meta = OFFER_META[offer.status];
            return (
              <li key={offer.offer_id}>
                <button
                  type="button"
                  onClick={() => onSelectOrder(offer.order_id)}
                  className="flex w-full items-center gap-3 px-5 py-2.5 text-left transition-colors hover:bg-slate-50 focus-visible:bg-slate-50 focus-visible:outline-none"
                >
                  <Badge tone={meta.tone} dot className="w-24 shrink-0 justify-center">
                    {meta.label}
                  </Badge>
                  <div className="min-w-0 flex-1">
                    <p className="truncate text-sm text-slate-900">
                      <span className="font-medium">{riderName(offer.rider_id)}</span>
                      <span className="text-slate-500"> · order </span>
                      <span className="font-mono text-xs font-medium text-brand-600">#{shortId(offer.order_id)}</span>
                    </p>
                    <p className="truncate text-xs text-slate-500">
                      {km(offer.distance_km)} away · attempt {offer.attempt} · {offerOutcome(offer, now, timeoutSeconds)}
                    </p>
                  </div>
                  <div className="flex shrink-0 flex-col items-end gap-1">
                    {offer.batched_with && (
                      <Badge tone="violet">
                        <Layers className="size-3" /> Batched
                      </Badge>
                    )}
                    <span className="text-[11px] text-slate-500 tabular-nums">{relativeTime(offer.created_at, now)}</span>
                  </div>
                </button>
              </li>
            );
          })}
        </ul>
      )}
    </Card>
  );
}
