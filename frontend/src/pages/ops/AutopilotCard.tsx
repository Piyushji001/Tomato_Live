import { Bot, MapPinned, Play, RotateCcw, Square } from "lucide-react";
import { useState } from "react";
import { Button, ButtonLink, Card, EmptyState, ErrorNote, Input, Label } from "../../components/ui";
import { api } from "../../lib/api";
import type { DemoCity } from "../../lib/session";
import { useToast } from "../../lib/toast";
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
export function AutopilotCard({ city, token, onReset }: { city: DemoCity | null; token: string; onReset: () => void }) {
  const state = useFleet();
  const toast = useToast();
  const [settings, setSettings] = useState<FleetSettings>(state.settings);
  const [confirmingReset, setConfirmingReset] = useState(false);
  const [resetting, setResetting] = useState(false);
  const [resetError, setResetError] = useState<unknown>(null);

  const handleReset = async () => {
    setResetting(true);
    setResetError(null);
    try {
      fleet.reset();
      const res = await api.ops.reset(token);
      setConfirmingReset(false);
      onReset();
      toast.push({
        tone: "success",
        title: "Simulation data reset",
        description: `Cleared ${res.deleted.orders} orders, ${res.deleted.offers} offers and ${res.deleted.eval_actors} demo actors.`,
      });
    } catch (err) {
      setResetError(err);
    } finally {
      setResetting(false);
    }
  };

  const resetBar = confirmingReset ? (
    <div className="mb-4 rounded-lg bg-rose-50 px-3 py-2.5 text-xs text-rose-800 ring-1 ring-inset ring-rose-200">
      <p className="font-medium">Clear all orders, offers and demo actors?</p>
      <p className="mt-0.5 text-rose-700">Your admin login, seeded demo logins and registered accounts stay intact.</p>
      <div className="mt-2.5 flex items-center gap-2">
        <Button size="sm" variant="danger" loading={resetting} onClick={handleReset}>
          Confirm reset
        </Button>
        <Button size="sm" variant="ghost" disabled={resetting} onClick={() => setConfirmingReset(false)}>
          Cancel
        </Button>
      </div>
    </div>
  ) : null;

  if (!city) {
    return (
      <Card
        title="City autopilot"
        icon={Bot}
        actions={
          <Button size="sm" variant="ghost" icon={RotateCcw} disabled={resetting} onClick={() => setConfirmingReset(true)}>
            Reset data
          </Button>
        }
      >
        {resetBar}
        {resetError ? <ErrorNote error={resetError} className="mb-4" /> : null}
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
        <div className="flex items-center gap-1.5">
          <Button size="sm" variant="ghost" icon={RotateCcw} disabled={resetting} onClick={() => setConfirmingReset(true)}>
            Reset
          </Button>
          {state.running ? (
            <Button size="sm" variant="danger" icon={Square} onClick={() => fleet.stop()}>
              Stop
            </Button>
          ) : (
            <Button size="sm" icon={Play} onClick={() => fleet.start(city, settings)}>
              Start
            </Button>
          )}
        </div>
      }
    >
      {resetBar}
      {resetError ? <ErrorNote error={resetError} className="mb-4" /> : null}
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
