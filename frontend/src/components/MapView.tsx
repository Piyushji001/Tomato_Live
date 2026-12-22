// Map with restaurant / home / rider markers. Rider markers glide smoothly between location pings.
import L from "leaflet";
import { useEffect, useMemo, useRef, useState } from "react";
import { MapContainer, Marker, Polyline, TileLayer, Tooltip, useMap } from "react-leaflet";
import type { LatLng } from "../lib/types";

export type MarkerKind = "restaurant" | "home" | "rider" | "rider-busy" | "rider-offline";

export interface MapMarker {
  id: string;
  position: LatLng;
  kind: MarkerKind;
  label?: string;
  highlight?: boolean;
}

export interface MapRoute {
  from: LatLng;
  to: LatLng;
  color?: string;
  dashed?: boolean;
}

// Lucide icon paths (bike, utensils, house), drawn white on a coloured disc.
const GLYPHS: Record<"restaurant" | "home" | "rider", string> = {
  rider:
    '<circle cx="18.5" cy="17.5" r="3.5"/><circle cx="5.5" cy="17.5" r="3.5"/><circle cx="15" cy="5" r="1"/><path d="M12 17.5V14l-3-3 4-3 2 3h2"/>',
  restaurant:
    '<path d="M3 2v7c0 1.1.9 2 2 2h4a2 2 0 0 0 2-2V2"/><path d="M7 2v20"/><path d="M21 15V2a5 5 0 0 0-5 5v6c0 1.1.9 2 2 2h3Zm0 0v7"/>',
  home: '<path d="M15 21v-8a1 1 0 0 0-1-1h-4a1 1 0 0 0-1 1v8"/><path d="M3 10a2 2 0 0 1 .709-1.528l7-5.999a2 2 0 0 1 2.582 0l7 5.999A2 2 0 0 1 21 10v9a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z"/>',
};

const COLORS: Record<MarkerKind, string> = {
  restaurant: "#e23744",
  home: "#0f172a",
  rider: "#10b981",
  "rider-busy": "#7c3aed",
  "rider-offline": "#94a3b8",
};

function buildIcon(kind: MarkerKind, highlight: boolean): L.DivIcon {
  const glyph = kind.startsWith("rider") ? "rider" : (kind as "restaurant" | "home");
  const color = COLORS[kind];
  const size = highlight ? 38 : 30;
  const pulse =
    highlight && glyph === "rider"
      ? `<span class="marker-pulse" style="position:absolute;inset:0;border-radius:9999px;background:${color};"></span>`
      : "";
  const html = `
    <div style="position:relative;width:${size}px;height:${size}px;">
      ${pulse}
      <div style="position:relative;width:${size}px;height:${size}px;border-radius:9999px;background:${color};color:#fff;
        display:flex;align-items:center;justify-content:center;box-shadow:0 4px 12px rgba(15,23,42,.25);border:2px solid #fff;">
        <svg viewBox="0 0 24 24" width="${Math.round(size * 0.5)}" height="${Math.round(size * 0.5)}" fill="none"
          stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round">${GLYPHS[glyph]}</svg>
      </div>
    </div>`;
  return L.divIcon({ html, className: "", iconSize: [size, size], iconAnchor: [size / 2, size / 2] });
}

/** Tween from the previous position to the new one so a marker moves continuously instead of jumping. */
function useGlide(lat: number, lng: number, durationMs = 1200): LatLng {
  const [pos, setPos] = useState<LatLng>({ lat, lng });
  const current = useRef<LatLng>({ lat, lng });
  useEffect(() => {
    const from = current.current;
    const start = performance.now();
    let frame = 0;
    const step = (t: number) => {
      const k = Math.min(1, (t - start) / durationMs);
      const next = { lat: from.lat + (lat - from.lat) * k, lng: from.lng + (lng - from.lng) * k };
      current.current = next;
      setPos(next);
      if (k < 1) frame = requestAnimationFrame(step);
    };
    frame = requestAnimationFrame(step);
    return () => cancelAnimationFrame(frame);
  }, [lat, lng, durationMs]);
  return pos;
}

function GlidingMarker({ marker }: { marker: MapMarker }) {
  const pos = useGlide(marker.position.lat, marker.position.lng);
  const highlight = Boolean(marker.highlight);
  const icon = useMemo(() => buildIcon(marker.kind, highlight), [marker.kind, highlight]);
  return (
    <Marker position={[pos.lat, pos.lng]} icon={icon} zIndexOffset={marker.kind.startsWith("rider") ? 500 : 0}>
      {marker.label && (
        <Tooltip direction="top" offset={[0, -16]} opacity={0.95}>
          {marker.label}
        </Tooltip>
      )}
    </Marker>
  );
}

/**
 * Fit the view to the markers, but only when `fitKey` changes (not on every rider ping).
 * Not animated: Leaflet's zoom animation finishes on a timer and throws if the user has left the page by then.
 */
function FitBounds({ points, fitKey }: { points: LatLng[]; fitKey: string }) {
  const map = useMap();
  const pointsRef = useRef(points);
  useEffect(() => {
    pointsRef.current = points;
  });
  useEffect(() => {
    const pts = pointsRef.current;
    if (pts.length === 0) return;
    if (pts.length === 1) {
      map.setView([pts[0].lat, pts[0].lng], 15, { animate: false });
      return;
    }
    map.fitBounds(L.latLngBounds(pts.map((p) => [p.lat, p.lng] as [number, number])), { padding: [48, 48], maxZoom: 16, animate: false });
  }, [fitKey, map]);
  return null;
}

export function MapView({
  markers,
  routes = [],
  center,
  fitKey,
  className = "h-80",
}: {
  markers: MapMarker[];
  routes?: MapRoute[];
  center?: LatLng;
  /** Change this string to re-fit the map to the markers. Defaults to the set of marker ids. */
  fitKey?: string;
  className?: string;
}) {
  const start = center ?? markers[0]?.position ?? { lat: 12.9352, lng: 77.6245 };
  const key =
    fitKey ??
    markers
      .map((m) => m.id)
      .sort()
      .join(",");
  return (
    <div className={`isolate overflow-hidden rounded-xl ring-1 ring-slate-200 ${className}`}>
      <MapContainer center={[start.lat, start.lng]} zoom={14} scrollWheelZoom className="size-full bg-slate-100">
        <TileLayer
          url="https://{s}.basemaps.cartocdn.com/rastertiles/voyager/{z}/{x}/{y}{r}.png"
          attribution='&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> &copy; <a href="https://carto.com/">CARTO</a>'
          subdomains="abcd"
          maxZoom={19}
        />
        {routes.map((r, i) => (
          <Polyline
            key={i}
            positions={[
              [r.from.lat, r.from.lng],
              [r.to.lat, r.to.lng],
            ]}
            pathOptions={{ color: r.color ?? "#e23744", weight: 3, opacity: 0.75, dashArray: r.dashed ? "6 8" : undefined }}
          />
        ))}
        {markers.map((m) => (
          <GlidingMarker key={m.id} marker={m} />
        ))}
        <FitBounds points={markers.map((m) => m.position)} fitKey={key} />
      </MapContainer>
    </div>
  );
}
