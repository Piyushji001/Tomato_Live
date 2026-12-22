import { useCallback, useEffect, useRef, useState } from "react";
import { api } from "./api";
import { useSession } from "./session";
import type { TrackingEvent } from "./types";

interface PollResult<T> {
  key: string;
  data: T | null;
  /** JSON of `data`, so an unchanged poll does not re-render the screen. */
  json: string;
  error: unknown;
  settled: boolean;
}

/**
 * Run `fn` now and then every `intervalMs` while `fn` is not null and the tab is visible.
 * - `key` identifies what is being polled (e.g. a rider id): results from a previous key are never shown.
 * - Responses are applied in request order: a slow older response never overwrites a newer one.
 * - Identical responses do not trigger a re-render; the last good data is kept when a refresh fails.
 */
export function usePolling<T>(fn: (() => Promise<T>) | null, intervalMs: number, key = "") {
  const [result, setResult] = useState<PollResult<T>>({ key, data: null, json: "", error: null, settled: false });
  const fnRef = useRef(fn);
  useEffect(() => {
    fnRef.current = fn;
  });
  const enabled = fn !== null;
  const issued = useRef(0); // sequence number of the latest request started
  const applied = useRef(0); // sequence number of the latest response applied

  const refresh = useCallback(async () => {
    const current = fnRef.current;
    if (!current) return;
    const seq = ++issued.current;
    try {
      const data = await current();
      if (seq < applied.current) return; // a newer response already landed
      applied.current = seq;
      const json = JSON.stringify(data);
      setResult((prev) =>
        prev.key === key && prev.settled && prev.error === null && prev.json === json
          ? prev
          : { key, data, json, error: null, settled: true },
      );
    } catch (error) {
      if (seq < applied.current) return;
      applied.current = seq;
      setResult((prev) => ({ ...prev, key, data: prev.key === key ? prev.data : null, error, settled: true }));
    }
  }, [key]);

  useEffect(() => {
    if (!enabled) return;
    let stopped = false;
    let timer: number | undefined;
    const loop = async () => {
      if (!document.hidden) await refresh();
      if (!stopped) timer = window.setTimeout(loop, intervalMs);
    };
    const onVisible = () => {
      if (!document.hidden) void refresh(); // catch up immediately when the tab comes back
    };
    void loop();
    document.addEventListener("visibilitychange", onVisible);
    return () => {
      stopped = true;
      window.clearTimeout(timer);
      document.removeEventListener("visibilitychange", onVisible);
    };
  }, [enabled, intervalMs, refresh]);

  const fresh = enabled && result.key === key;
  return {
    data: fresh ? result.data : null,
    error: fresh ? result.error : null,
    loading: enabled && !(fresh && result.settled),
    refresh,
  };
}

/** Re-render every `ms` (for countdowns and "x seconds ago" labels). */
export function useNow(ms = 1000): number {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    const t = window.setInterval(() => setNow(Date.now()), ms);
    return () => window.clearInterval(t);
  }, [ms]);
  return now;
}

const TERMINAL = new Set(["DELIVERED", "CANCELLED"]);

export interface TrackingState {
  connected: boolean;
  latest: TrackingEvent | null;
  events: TrackingEvent[];
  ended: boolean;
}

const EMPTY_TRACKING: TrackingState = { connected: false, latest: null, events: [], ended: false };

/**
 * Live order tracking over Server-Sent Events.
 * EventSource cannot send headers, so the JWT goes in ?token=. Events are unnamed (`onmessage`);
 * the kind is in `type`. We close the stream ourselves after a terminal status so the browser
 * does not auto-reconnect forever.
 */
export function useOrderTracking(orderId: string | null | undefined, token: string | null | undefined): TrackingState {
  const streamKey = orderId && token ? `${orderId}:${token}` : "";
  const [state, setState] = useState<TrackingState & { key: string }>({ ...EMPTY_TRACKING, key: streamKey });

  useEffect(() => {
    if (!orderId || !token) return;
    const key = `${orderId}:${token}`;
    const es = new EventSource(`/api/orders/${orderId}/track?token=${encodeURIComponent(token)}`);
    const patch = (fn: (s: TrackingState) => TrackingState) =>
      setState((prev) => ({ ...fn(prev.key === key ? prev : EMPTY_TRACKING), key }));
    es.onopen = () => patch((s) => ({ ...s, connected: true }));
    es.onerror = () => patch((s) => ({ ...s, connected: false }));
    es.onmessage = (msg) => {
      let event: TrackingEvent;
      try {
        event = JSON.parse(msg.data) as TrackingEvent;
      } catch {
        return;
      }
      const ended = TERMINAL.has(event.status);
      patch((s) => ({ connected: !ended, latest: event, events: [event, ...s.events].slice(0, 80), ended }));
      if (ended) es.close();
    };
    return () => es.close();
  }, [orderId, token]);

  return state.key === streamKey && streamKey ? state : EMPTY_TRACKING;
}

const restaurantNames = new Map<string, string>(); // names rarely change: one lookup per restaurant per page load

/** A restaurant's display name: this device's session first (demo city), otherwise looked up once from the API. */
export function useRestaurantName(restaurantId: string, token: string): string {
  const { actorById } = useSession();
  const known = actorById(restaurantId)?.name;
  const [fetched, setFetched] = useState<{ id: string; name: string } | null>(null);
  useEffect(() => {
    if (known || restaurantNames.has(restaurantId)) return;
    let cancelled = false;
    api
      .restaurant(token, restaurantId)
      .then((r) => {
        restaurantNames.set(restaurantId, r.name);
        if (!cancelled) setFetched({ id: restaurantId, name: r.name });
      })
      .catch(() => undefined); // the generic label below is good enough
    return () => {
      cancelled = true;
    };
  }, [known, restaurantId, token]);
  return known ?? restaurantNames.get(restaurantId) ?? (fetched?.id === restaurantId ? fetched.name : "Restaurant");
}
