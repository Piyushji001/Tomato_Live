import {
  ArrowRight,
  Bike,
  Bot,
  ChefHat,
  LayoutDashboard,
  MapPinned,
  Radio,
  RefreshCw,
  ShieldCheck,
  ShoppingBag,
  Sparkles,
  Trash2,
} from "lucide-react";
import { useState, type FormEvent } from "react";
import { Link } from "react-router";
import { AdminLogin } from "../components/AdminLogin";
import { MapView, type MapMarker } from "../components/MapView";
import { Badge, Button, ButtonLink, Card, ErrorNote, Input, Label, PageHeader, Select } from "../components/ui";
import { CITY_PRESETS, useSession } from "../lib/session";

function CitySetup() {
  const { createCity } = useSession();
  const [presetKey, setPresetKey] = useState(CITY_PRESETS[0].key);
  const [riders, setRiders] = useState(8);
  const [restaurants, setRestaurants] = useState(4);
  const [customers, setCustomers] = useState(4);
  const [capacity, setCapacity] = useState(2);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const preset = CITY_PRESETS.find((p) => p.key === presetKey) ?? CITY_PRESETS[0];

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      await createCity({ preset, riders, restaurants, customers, capacity });
    } catch (err) {
      setError(err);
    } finally {
      setBusy(false);
    }
  };

  const count = (value: number, set: (n: number) => void, min: number, max: number, id: string, label: string) => (
    <div>
      <Label htmlFor={id}>{label}</Label>
      <Input
        id={id}
        type="number"
        min={min}
        max={max}
        value={value}
        onChange={(e) => set(Math.max(min, Math.min(max, Number(e.target.value) || min)))}
      />
    </div>
  );

  return (
    <Card
      title="Create a demo city"
      subtitle="Demo mode: ready-made riders, restaurants and customers, created through POST /api/eval/actors."
      icon={MapPinned}
    >
      <form onSubmit={submit} className="space-y-4">
        <div>
          <Label htmlFor="area">Area</Label>
          <Select id="area" value={presetKey} onChange={(e) => setPresetKey(e.target.value)}>
            {CITY_PRESETS.map((p) => (
              <option key={p.key} value={p.key}>
                {p.name}
              </option>
            ))}
          </Select>
        </div>
        <div className="grid grid-cols-2 gap-3 sm:grid-cols-4">
          {count(riders, setRiders, 1, 50, "riders", "Riders")}
          {count(restaurants, setRestaurants, 1, 10, "restaurants", "Restaurants")}
          {count(customers, setCustomers, 1, 8, "customers", "Customers")}
          {count(capacity, setCapacity, 1, 5, "capacity", "Rider capacity")}
        </div>
        <ErrorNote error={error} />
        <Button type="submit" size="lg" loading={busy} icon={Sparkles} className="w-full sm:w-auto">
          Create demo city
        </Button>
        <p className="text-xs text-slate-500">
          Needs <code className="rounded bg-slate-100 px-1">EVAL_ENABLED=true</code> on the server. Without it,{" "}
          <Link to="/login" className="font-medium text-brand-600 hover:underline">
            use your own accounts
          </Link>
          .
        </p>
      </form>
      <MapView markers={[]} center={preset.center} fitKey={preset.key} className="mt-5 h-56" />
    </Card>
  );
}

function CityOverview() {
  const { city, resetCity } = useSession();
  if (!city) return null;
  const markers: MapMarker[] = [
    ...city.restaurants.map((r) => ({ id: r.id, position: r, kind: "restaurant" as const, label: r.name })),
    ...city.customers.map((c) => ({ id: c.id, position: c, kind: "home" as const, label: `${c.name} (home)` })),
    ...city.riders.map((r) => ({ id: r.id, position: r, kind: "rider" as const, label: r.name })),
  ];
  return (
    <Card
      title={city.name}
      subtitle={`Created ${new Date(city.createdAt).toLocaleString()}`}
      icon={MapPinned}
      actions={
        <Button variant="ghost" size="sm" icon={Trash2} onClick={resetCity}>
          Reset
        </Button>
      }
      bodyClassName="p-0"
    >
      <div className="flex flex-wrap gap-2 px-5 pt-4">
        <Badge tone="brand">{city.restaurants.length} restaurants</Badge>
        <Badge tone="green">{city.riders.length} riders</Badge>
        <Badge tone="slate">{city.customers.length} customers</Badge>
        <Badge tone="violet">capacity {city.riders[0]?.capacity ?? 2} per rider</Badge>
      </div>
      <div className="p-5">
        <MapView markers={markers} className="h-80" />
      </div>
    </Card>
  );
}

const JOURNEY = [
  {
    to: "/customer",
    icon: ShoppingBag,
    title: "Order food",
    text: "Pick a restaurant, place an order with an Idempotency-Key and pay through the signed mock provider.",
  },
  {
    to: "/restaurant",
    icon: ChefHat,
    title: "Cook it",
    text: "The restaurant accepts only once payment succeeds, then marks the order ready. Dispatch starts.",
  },
  {
    to: "/rider",
    icon: Bike,
    title: "Deliver it",
    text: "The nearest free rider gets a 30-second offer. Accept, then drive with autopilot.",
  },
  {
    to: "/ops",
    icon: LayoutDashboard,
    title: "Watch the city",
    text: "Live rider map, delay reasons, dispatch safety checks, and a one-click city simulation.",
  },
];

const FEATURES = [
  {
    icon: ShieldCheck,
    title: "No double assignment",
    text: "Row locks, conditional updates and unique indexes in Postgres. One order, one rider, never over capacity.",
  },
  {
    icon: Radio,
    title: "Live tracking",
    text: "Server-Sent Events push status and rider position. The ETA is recomputed on every 5-second ping.",
  },
  {
    icon: RefreshCw,
    title: "Idempotent by design",
    text: "Retried orders and re-delivered payment webhooks are applied exactly once. Forged and replayed webhooks are rejected.",
  },
  {
    icon: Bot,
    title: "Grounded AI support",
    text: "Answers come from tool calls on real order data, behind a guardrail that refuses invented statuses.",
  },
];

export function HomePage() {
  const { city } = useSession();
  return (
    <div>
      <PageHeader
        eyebrow="Tomato Live"
        title="Real-time dispatch & delivery tracking"
        description="The nearest free rider is offered every ready order within seconds, nobody is double-booked, and customers watch their rider move with a live ETA."
        actions={
          <>
            <ButtonLink to="/login">Sign in / Register</ButtonLink>
            <ButtonLink to="/docs" external>
              API docs
            </ButtonLink>
          </>
        }
      />

      <div className="grid gap-6 lg:grid-cols-3">
        <div className="space-y-6 lg:col-span-2">
          {city ? <CityOverview /> : <CitySetup />}
          <div>
            <h2 className="mb-3 text-sm font-semibold text-slate-900">Under the hood</h2>
            <div className="grid gap-4 sm:grid-cols-2">
              {FEATURES.map((f) => (
                <div key={f.title} className="rounded-xl border border-slate-200/80 bg-white p-5 shadow-card">
                  <f.icon className="size-5 text-brand-500" />
                  <h3 className="mt-3 text-sm font-semibold text-slate-900">{f.title}</h3>
                  <p className="mt-1 text-xs leading-relaxed text-slate-500">{f.text}</p>
                </div>
              ))}
            </div>
          </div>
        </div>
        <div className="space-y-6">
          <Card title="Try the full journey" icon={Sparkles} bodyClassName="p-2">
            <ul>
              {JOURNEY.map((step, i) => (
                <li key={step.to}>
                  <Link to={step.to} className="group flex gap-3 rounded-lg p-3 transition-colors hover:bg-slate-50">
                    <span className="flex size-8 shrink-0 items-center justify-center rounded-lg bg-brand-50 text-brand-600 ring-1 ring-brand-100">
                      <step.icon className="size-4" />
                    </span>
                    <div className="min-w-0 flex-1">
                      <div className="flex items-center gap-2 text-sm font-medium text-slate-900">
                        <span className="text-slate-500">{i + 1}.</span> {step.title}
                        <ArrowRight className="size-3.5 text-slate-300 transition-transform group-hover:translate-x-0.5 group-hover:text-slate-500" />
                      </div>
                      <p className="mt-0.5 text-xs leading-relaxed text-slate-500">{step.text}</p>
                    </div>
                  </Link>
                </li>
              ))}
            </ul>
          </Card>
          <AdminLogin />
        </div>
      </div>
    </div>
  );
}
