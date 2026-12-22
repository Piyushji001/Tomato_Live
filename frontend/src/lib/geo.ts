import type { LatLng } from "./types";

const EARTH_RADIUS_KM = 6371.0088;
const rad = (d: number) => (d * Math.PI) / 180;

export function haversineKm(a: LatLng, b: LatLng): number {
  const dLat = rad(b.lat - a.lat);
  const dLng = rad(b.lng - a.lng);
  const h = Math.sin(dLat / 2) ** 2 + Math.cos(rad(a.lat)) * Math.cos(rad(b.lat)) * Math.sin(dLng / 2) ** 2;
  return 2 * EARTH_RADIUS_KM * Math.asin(Math.min(1, Math.sqrt(h)));
}

/** Move `stepKm` from `from` toward `to` (straight line). Returns the new point and whether we arrived. */
export function moveTowards(from: LatLng, to: LatLng, stepKm: number): { position: LatLng; arrived: boolean } {
  const remaining = haversineKm(from, to);
  if (remaining <= stepKm || remaining === 0) return { position: { ...to }, arrived: true };
  const f = stepKm / remaining;
  return { position: { lat: from.lat + (to.lat - from.lat) * f, lng: from.lng + (to.lng - from.lng) * f }, arrived: false };
}

/** Compass bearing in degrees (0 = north). */
export function bearing(from: LatLng, to: LatLng): number {
  const y = Math.sin(rad(to.lng - from.lng)) * Math.cos(rad(to.lat));
  const x =
    Math.cos(rad(from.lat)) * Math.sin(rad(to.lat)) - Math.sin(rad(from.lat)) * Math.cos(rad(to.lat)) * Math.cos(rad(to.lng - from.lng));
  return ((Math.atan2(y, x) * 180) / Math.PI + 360) % 360;
}

/** Uniformly random point within `maxKm` of `center`. */
export function randomPointNear(center: LatLng, maxKm: number, random: () => number = Math.random): LatLng {
  const angularDistance = (maxKm * Math.sqrt(random())) / EARTH_RADIUS_KM;
  const direction = random() * 2 * Math.PI;
  const deg = (r: number) => (r * 180) / Math.PI;
  return {
    lat: center.lat + deg(angularDistance * Math.cos(direction)),
    lng: center.lng + deg((angularDistance * Math.sin(direction)) / Math.cos(rad(center.lat))),
  };
}
