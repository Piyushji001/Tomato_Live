// Module-level singleton around FleetSimulator, so the city autopilot keeps running while you
// navigate to other screens and the ops dashboard re-attaches to it when you come back.
import { useSyncExternalStore } from "react";
import { FleetSimulator, type FleetSnapshot, type RiderBotState } from "../../lib/autopilot";
import type { DemoCity } from "../../lib/session";

export interface FleetSettings {
  speedKmph: number;
  prepSeconds: number;
  orderEverySeconds: number;
}

// Balanced for ~10 riders (capacity 2 each). Faster ordering builds a backlog, which is a useful demo of surge: try 3s.
const DEFAULT_FLEET_SETTINGS: FleetSettings = { speedKmph: 120, prepSeconds: 5, orderEverySeconds: 10 };

interface FleetLogLine {
  at: number;
  message: string;
}

export interface FleetState {
  /** Identifies the demo city the simulator was started for (null when it never ran). */
  cityKey: string | null;
  running: boolean;
  settings: FleetSettings;
  ordersPlaced: number;
  riders: RiderBotState[];
  log: FleetLogLine[];
}

const LOG_LIMIT = 40;
const EMIT_EVERY_MS = 400; // rider bots report several times a second; the UI does not need more than this

export function cityKeyOf(city: DemoCity): string {
  return `${city.name}@${city.createdAt}`;
}

/** Log line for a rider's latest action (accepted / batched / picked up / delivered / declined). */
function describeTransition(prev: RiderBotState, next: RiderBotState): string | null {
  if (next.lastAction === prev.lastAction || next.lastAction === "Starting" || next.lastAction === "Paused") return null;
  return `${next.name}: ${next.lastAction}`;
}

class FleetManager {
  private sim: FleetSimulator | null = null;
  private detach: (() => void) | null = null;
  private listeners = new Set<() => void>();
  private emitTimer: number | undefined;
  private seenSimLog = new Set<string>();
  private state: FleetState = {
    cityKey: null,
    running: false,
    settings: DEFAULT_FLEET_SETTINGS,
    ordersPlaced: 0,
    riders: [],
    log: [],
  };

  subscribe = (listener: () => void): (() => void) => {
    this.listeners.add(listener);
    return () => this.listeners.delete(listener);
  };

  getSnapshot = (): FleetState => this.state;

  start(city: DemoCity, settings: FleetSettings): void {
    this.stop();
    const sim = new FleetSimulator(city, {
      speedKmph: settings.speedKmph,
      prepSeconds: settings.prepSeconds,
      orderEveryMs: settings.orderEverySeconds * 1000,
    });
    this.sim = sim;
    this.seenSimLog.clear();
    this.state = { ...this.state, cityKey: cityKeyOf(city), settings, ordersPlaced: 0, riders: [], log: [] };
    this.detach = sim.subscribe((snapshot) => this.onSnapshot(snapshot));
    sim.start();
  }

  stop(): void {
    if (!this.sim) return;
    this.sim.stop(); // emits a final snapshot (running: false + "Autopilot stopped") before we detach
    this.detach?.();
    this.detach = null;
    this.sim = null;
    this.flush();
  }

  reset(): void {
    this.stop();
    this.seenSimLog.clear();
    this.state = {
      cityKey: null,
      running: false,
      settings: this.state.settings,
      ordersPlaced: 0,
      riders: [],
      log: [],
    };
    this.flush();
  }

  private pushLog(log: FleetLogLine[], lines: FleetLogLine[]): FleetLogLine[] {
    return [...lines, ...log].slice(0, LOG_LIMIT);
  }

  private onSnapshot(snapshot: FleetSnapshot): void {
    const previous = new Map(this.state.riders.map((r) => [r.riderId, r]));
    const lines: FleetLogLine[] = [];
    for (const rider of snapshot.riders) {
      const before = previous.get(rider.riderId);
      const message = before ? describeTransition(before, rider) : null;
      if (message) lines.push({ at: Date.now(), message });
    }
    // The simulator's own log (orders placed, restaurants cooking) is merged in once per line.
    for (const line of [...snapshot.log].reverse()) {
      const id = `${line.at}|${line.message}`;
      if (this.seenSimLog.has(id)) continue;
      this.seenSimLog.add(id);
      if (this.seenSimLog.size > 500) this.seenSimLog.delete(this.seenSimLog.values().next().value as string); // bounded
      lines.push(line);
    }
    lines.sort((a, b) => b.at - a.at);
    this.state = {
      ...this.state,
      running: snapshot.running,
      ordersPlaced: snapshot.ordersPlaced,
      riders: snapshot.riders,
      log: lines.length ? this.pushLog(this.state.log, lines) : this.state.log,
    };
    this.scheduleEmit();
  }

  private scheduleEmit(): void {
    if (this.emitTimer !== undefined) return;
    this.emitTimer = window.setTimeout(() => this.flush(), EMIT_EVERY_MS);
  }

  private flush(): void {
    window.clearTimeout(this.emitTimer);
    this.emitTimer = undefined;
    this.listeners.forEach((listener) => listener());
  }
}

export const fleet = new FleetManager();

/** React binding: re-renders when the fleet state changes. */
export function useFleet(): FleetState {
  return useSyncExternalStore(fleet.subscribe, fleet.getSnapshot);
}
