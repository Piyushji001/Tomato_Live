import { Activity, MapPin, Radio, Wifi } from "lucide-react";
import { Card, LiveDot } from "../../components/ui";
import { cx } from "../../lib/cx";
import { STATUS_META, clockSeconds, etaText, km } from "../../lib/format";
import type { TrackingState } from "../../lib/hooks";
import type { TrackingEvent } from "../../lib/types";

const EVENT_LABELS: Record<string, string> = {
  CREATED: "Order placed",
  PAYMENT_SUCCEEDED: "Payment received",
  RIDER_ASSIGNED: "Rider assigned",
};

function describe(event: TrackingEvent): string {
  if (event.type === "snapshot") return `Connected · ${STATUS_META[event.status].label}`;
  if (event.type === "location") {
    const distance = event.eta.distance_km;
    return distance != null ? `Rider moved · ${km(distance)} to next stop` : "Rider moved";
  }
  if (event.event === "STATUS_CHANGED") return STATUS_META[event.status].label;
  return event.event ? (EVENT_LABELS[event.event] ?? event.event.replaceAll("_", " ").toLowerCase()) : "Update";
}

const ICONS = { snapshot: Wifi, status: Activity, location: MapPin };
const ICON_TONES = {
  snapshot: "bg-slate-100 text-slate-500",
  status: "bg-brand-50 text-brand-600",
  location: "bg-emerald-50 text-emerald-600",
};

/** The raw Server-Sent Events stream for this order, newest first. */
export function EventFeed({ orderId, tracking }: { orderId: string; tracking: TrackingState }) {
  const events = tracking.events.slice(0, 15);
  return (
    <Card
      title="Live updates"
      subtitle={`Server-Sent Events · /api/orders/${orderId.slice(0, 8)}…/track`}
      icon={Radio}
      actions={
        <LiveDot live={tracking.connected} label={tracking.ended ? "Stream closed" : tracking.connected ? "Streaming" : "Connecting"} />
      }
      bodyClassName="p-0"
    >
      {events.length === 0 ? (
        <p className="px-5 py-6 text-sm text-slate-500">Waiting for the first event...</p>
      ) : (
        <ol className="max-h-[26rem] divide-y divide-slate-100 overflow-y-auto">
          {events.map((event, i) => {
            const Icon = ICONS[event.type];
            return (
              <li key={`${event.ts}-${i}`} className="flex items-center gap-3 px-5 py-2.5">
                <span className={cx("flex size-7 shrink-0 items-center justify-center rounded-full", ICON_TONES[event.type])}>
                  <Icon className="size-3.5" />
                </span>
                <span className="min-w-0 flex-1 truncate text-sm text-slate-700">{describe(event)}</span>
                <span className="hidden shrink-0 text-xs whitespace-nowrap text-slate-500 tabular-nums sm:inline">
                  ETA {etaText(event.eta.seconds)}
                </span>
                <time className="shrink-0 text-right text-xs whitespace-nowrap text-slate-500 tabular-nums" dateTime={event.ts}>
                  {clockSeconds(event.ts)}
                </time>
              </li>
            );
          })}
        </ol>
      )}
    </Card>
  );
}
