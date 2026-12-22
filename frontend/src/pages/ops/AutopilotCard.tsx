import { Bot, MapPinned, Play, Square } from "lucide-react";
import { useState } from "react";
import { Button, ButtonLink, Card, EmptyState, Input, Label } from "../../components/ui";
import type { DemoCity } from "../../lib/session";
import { fleet, useFleet, type FleetSettings } from "./fleet";

const LIMITS: Record<keyof FleetSettings, { min: number; max: number; label: string; unit: string }> = {
  speedKmph: { min: 10, max: 200, label: "Rider speed", unit: "km/h" },
  prepSeconds: { min: 1, max: 120, label: "Prep time", unit: "s" },
  orderEverySeconds: { min: 1, max: 60, label: "Order every", unit: "s" },
};

const logTime = (at: number) =>
  new Date(at).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit", hour12: false });

function clamp(key: keyof FleetSettings, value: number): number {
  const { min, max } = LIMITS[key];
  return Math.max(min, Math.min(max, Number.isFinite(value) ? value : min));
}

/** Start/stop the whole demo city on autopilot: customers order, restaurants cook, riders drive (all via the real API). */
export function AutopilotCard({ city }: { city: DemoCity | null }) {
  const state = useFleet();
  const [settings, setSettings] = useState<FleetSettings>(state.settings);

  if (!city) {
    return (
      <Card title="City autopilot" icon={Bot}>
        <EmptyState
          icon={MapPinned}
          title="No demo city"
          description="Create a demo city on the Overview page to run the simulation."
          action={
            <ButtonLink to="/" size="sm">
              Go to Overview
            </ButtonLink>
          }
        />
      </Card>
    );
  }

  const phases = { idle: 0, to_pickup: 0, to_dropoff: 0 };
  for (const rider of state.riders) phases[rider.phase] += 1;
  const delivered = state.riders.reduce((sum, r) => sum + r.delivered, 0);
  const active = state.running ? state.settings : settings;

  return (
    <Card
      title="City autopilot"
      subtitle="Customers order, restaurants cook, riders drive: all through the real API"
      icon={Bot}
      actions={
        state.running ? (
          <Button size="sm" variant="danger" icon={Square} onClick={() => fleet.stop()}>
            Stop
          </Button>
        ) : (
          <Button size="sm" icon={Play} onClick={() => fleet.start(city, settings)}>
            Start
          </Button>
        )
      }
    >
      <div className="grid grid-cols-3 gap-3">
        {(Object.keys(LIMITS) as (keyof FleetSettings)[]).map((key) => (
          <div key={key}>
            <Label htmlFor={`fleet-${key}`}>{LIMITS[key].label}</Label>
            <div className="relative">
              <Input
                id={`fleet-${key}`}
                type="number"
                min={LIMITS[key].min}
                max={LIMITS[key].max}
                value={active[key]}
                disabled={state.running}
                className="pr-10 disabled:bg-slate-50 disabled:text-slate-500"
                onChange={(e) => setSettings((s) => ({ ...s, [key]: clamp(key, Number(e.target.value)) }))}
              />
              <span className="pointer-events-none absolute inset-y-0 right-2.5 flex items-center text-xs text-slate-500">
                {LIMITS[key].unit}
              </span>
            </div>
          </div>
        ))}
      </div>

      <dl className="mt-5 grid grid-cols-2 gap-2 text-center">
        {[
          { label: "Orders placed", value: state.ordersPlaced },
          { label: "Delivered", value: delivered },
          { label: "To restaurant", value: phases.to_pickup },
          { label: "To customer", value: phases.to_dropoff },
        ].map((item) => (
          <div key={item.label} className="rounded-lg bg-slate-50 px-2 py-2">
            <dt className="text-[11px] font-medium text-slate-500">{item.label}</dt>
            <dd className="mt-0.5 text-lg font-semibold text-slate-900 tabular-nums">{item.value}</dd>
          </div>
        ))}
      </dl>
      <p className="mt-2 text-xs text-slate-500">
        {state.running
          ? `${phases.idle} of ${state.riders.length} riders idle and waiting for offers.`
          : "Stopped. Riders, restaurants and customers act only when you use their screens."}
      </p>

      <h3 className="mt-5 mb-2 text-xs font-semibold tracking-wide text-slate-500 uppercase">Activity</h3>
      {state.log.length === 0 ? (
        <p className="rounded-lg bg-slate-50 px-3 py-4 text-center text-xs text-slate-500">Start the autopilot to see live activity.</p>
      ) : (
        <ol className="space-y-1.5">
          {state.log.slice(0, 12).map((line) => (
            <li key={`${line.at}-${line.message}`} className="flex gap-3 text-xs leading-relaxed">
              <time className="shrink-0 text-slate-500 tabular-nums" dateTime={new Date(line.at).toISOString()}>
                {logTime(line.at)}
              </time>
              <span className="min-w-0 break-words text-slate-700">{line.message}</span>
            </li>
          ))}
        </ol>
      )}
    </Card>
  );
}
