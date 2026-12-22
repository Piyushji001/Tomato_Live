import { Check, Store } from "lucide-react";
import { Card, EmptyState, ErrorNote, Spinner } from "../../components/ui";
import { cx } from "../../lib/cx";
import { km } from "../../lib/format";
import type { Restaurant } from "../../lib/types";

const AVATAR_TONES = [
  "bg-rose-100 text-rose-700",
  "bg-amber-100 text-amber-800",
  "bg-emerald-100 text-emerald-700",
  "bg-sky-100 text-sky-700",
  "bg-violet-100 text-violet-700",
  "bg-orange-100 text-orange-700",
];

function initials(name: string): string {
  const words = name
    .replace(/[^A-Za-z ]/g, " ")
    .split(/\s+/)
    .filter(Boolean);
  return ((words[0]?.[0] ?? "") + (words[1]?.[0] ?? "")).toUpperCase() || "R";
}

function toneFor(id: string): string {
  let hash = 0;
  for (const ch of id) hash = (hash * 31 + ch.charCodeAt(0)) >>> 0;
  return AVATAR_TONES[hash % AVATAR_TONES.length];
}

export function RestaurantAvatar({ id, name, className }: { id: string; name: string; className?: string }) {
  return (
    <span
      aria-hidden
      className={cx("flex size-10 shrink-0 items-center justify-center rounded-lg text-sm font-semibold", toneFor(id), className)}
    >
      {initials(name)}
    </span>
  );
}

interface RestaurantPickerProps {
  restaurants: Restaurant[];
  loading: boolean;
  error: unknown;
  selectedId: string | null;
  subtitle: string;
  nameOf: (r: Restaurant) => string;
  onSelect: (id: string) => void;
}

export function RestaurantPicker({ restaurants, loading, error, selectedId, subtitle, nameOf, onSelect }: RestaurantPickerProps) {
  return (
    <Card title="Restaurants near you" subtitle={subtitle} icon={Store}>
      {loading && !restaurants.length ? (
        <div className="flex items-center gap-2 py-6 text-sm text-slate-500">
          <Spinner /> Finding restaurants...
        </div>
      ) : error && !restaurants.length ? (
        <ErrorNote error={error} />
      ) : !restaurants.length ? (
        <EmptyState
          icon={Store}
          title="No restaurants yet"
          description="Create a demo city with at least one restaurant on the Overview page."
        />
      ) : (
        <div className="grid gap-3 sm:grid-cols-2">
          {restaurants.map((r) => {
            const selected = r.id === selectedId;
            const name = nameOf(r);
            return (
              <button
                key={r.id}
                type="button"
                aria-pressed={selected}
                onClick={() => onSelect(r.id)}
                className={cx(
                  "flex items-center gap-3 rounded-xl border p-3 text-left transition-all focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-brand-500",
                  selected
                    ? "border-brand-200 bg-brand-50/60 ring-1 ring-brand-500"
                    : "border-slate-200 bg-white hover:border-slate-300 hover:bg-slate-50",
                )}
              >
                <RestaurantAvatar id={r.id} name={name} />
                <span className="min-w-0 flex-1">
                  <span className="block truncate text-sm font-semibold text-slate-900">{name}</span>
                  <span className="mt-0.5 block text-xs text-slate-500">
                    {km(r.distance_km)} away · {r.menu.length} dishes
                  </span>
                </span>
                {selected && (
                  <span className="flex size-5 shrink-0 items-center justify-center rounded-full bg-brand-600 text-white">
                    <Check className="size-3" />
                  </span>
                )}
              </button>
            );
          })}
        </div>
      )}
    </Card>
  );
}
