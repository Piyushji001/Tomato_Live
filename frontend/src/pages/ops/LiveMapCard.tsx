import { MapPinned } from "lucide-react";
import { MapView, type MapMarker, type MarkerKind } from "../../components/MapView";
import { Card, ErrorNote, LiveDot } from "../../components/ui";
import type { RiderBotState } from "../../lib/autopilot";
import { haversineKm } from "../../lib/geo";
import type { DemoCity } from "../../lib/session";
import type { OnlineRider } from "../../lib/types";

const CITY_RADIUS_KM = 15; // the API lists every online rider; only show the ones around this demo city

const LEGEND: { kind: MarkerKind; label: string; color: string }[] = [
  { kind: "rider", label: "Free rider", color: "bg-emerald-500" },
  { kind: "rider-busy", label: "On a delivery", color: "bg-violet-600" },
  { kind: "restaurant", label: "Restaurant", color: "bg-brand-500" },
];

/** Online riders (GET /api/ops/riders/online, every 2s) and the city's restaurants. */
export function LiveMapCard({
  city,
  riders,
  ridersError,
  bots,
  riderName,
}: {
  city: DemoCity | null;
  riders: OnlineRider[] | null;
  ridersError: unknown;
  /** Rider bot states while the city autopilot runs: used to colour riders that are on a delivery. */
  bots: RiderBotState[];
  riderName: (id: string) => string;
}) {
  const busy = new Set(bots.filter((b) => b.phase !== "idle").map((b) => b.riderId));
  const nearby = (riders ?? []).flatMap(({ id, lat, lng }) => {
    if (lat === null || lng === null) return [];
    return !city || haversineKm(city.center, { lat, lng }) <= CITY_RADIUS_KM ? [{ id, lat, lng }] : [];
  });

  const markers: MapMarker[] = [
    ...(city?.restaurants ?? []).map((r) => ({ id: r.id, position: r, kind: "restaurant" as const, label: r.name })),
    ...nearby.map((r) => ({
      id: r.id,
      position: { lat: r.lat, lng: r.lng },
      kind: (busy.has(r.id) ? "rider-busy" : "rider") as MarkerKind,
      label: `${riderName(r.id)}${busy.has(r.id) ? " · on a delivery" : ""}`,
    })),
  ];
  // Fit once when the city is known and once more when the first riders arrive; never on every poll.
  const fitKey = `${city?.createdAt ?? "none"}:${riders === null ? "loading" : "loaded"}`;

  return (
    <Card
      title="Live city"
      subtitle={city ? city.name : "All online riders"}
      icon={MapPinned}
      actions={<LiveDot live={riders !== null && !ridersError} label={`${nearby.length} riders online`} />}
      bodyClassName="p-0"
    >
      <div className="p-4 pb-0">
        {ridersError !== null && riders === null ? <ErrorNote error={ridersError} className="mb-3" /> : null}
        <MapView markers={markers} center={city?.center} fitKey={fitKey} className="h-[420px]" />
      </div>
      <ul className="flex flex-wrap items-center gap-x-5 gap-y-2 px-5 py-3 text-xs text-slate-600">
        {LEGEND.map((item) => (
          <li key={item.kind} className="flex items-center gap-1.5">
            <span className={`size-2.5 rounded-full ${item.color}`} />
            {item.label}
          </li>
        ))}
        <li className="ml-auto text-slate-500">Updates every 2s</li>
      </ul>
    </Card>
  );
}
