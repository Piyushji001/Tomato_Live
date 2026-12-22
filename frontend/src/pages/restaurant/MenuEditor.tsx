import { Plus, Trash2, UtensilsCrossed } from "lucide-react";
import { useState } from "react";
import { Button, Card, ErrorNote, Input, Spinner } from "../../components/ui";
import { api } from "../../lib/api";
import { usePolling } from "../../lib/hooks";
import { useToast } from "../../lib/toast";
import type { Actor, MenuItem } from "../../lib/types";
import { menuProblem, toDrafts, toMenuItems, type DishDraft } from "./menuDraft";

const REFRESH_MS = 60_000;

/** The restaurant's own menu (PUT /api/restaurants/{id}/menu). */
export function MenuEditor({ restaurant }: { restaurant: Actor }) {
  const { data, error, loading, refresh } = usePolling(
    () => api.restaurant(restaurant.token, restaurant.id),
    REFRESH_MS,
    `menu:${restaurant.id}`,
  );
  return (
    <Card title="Menu" subtitle="What customers can order. Open orders keep the prices they were placed at." icon={UtensilsCrossed}>
      {loading ? (
        <div className="flex items-center gap-2 text-sm text-slate-500">
          <Spinner /> Loading menu...
        </div>
      ) : data ? (
        // Keyed by the saved menu: a save (or a change from elsewhere) restarts the form from the server's version.
        <MenuForm key={JSON.stringify(data.menu)} restaurant={restaurant} menu={data.menu} onSaved={refresh} />
      ) : (
        <ErrorNote error={error} />
      )}
    </Card>
  );
}

function MenuForm({ restaurant, menu, onSaved }: { restaurant: Actor; menu: MenuItem[]; onSaved: () => Promise<void> }) {
  const toast = useToast();
  const [drafts, setDrafts] = useState<DishDraft[]>(() => toDrafts(menu));
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const dirty = JSON.stringify(drafts) !== JSON.stringify(toDrafts(menu));
  const problem = dirty ? menuProblem(drafts) : null;

  const edit = (index: number, patch: Partial<DishDraft>) =>
    setDrafts((list) => list.map((d, i) => (i === index ? { ...d, ...patch } : d)));

  const save = async () => {
    setSaving(true);
    setError(null);
    try {
      await api.saveMenu(restaurant.token, restaurant.id, toMenuItems(drafts));
      toast.push({ tone: "success", title: "Menu saved" });
      await onSaved();
    } catch (err) {
      setError(err);
    } finally {
      setSaving(false);
    }
  };

  return (
    <form
      className="space-y-3"
      onSubmit={(e) => {
        e.preventDefault();
        void save();
      }}
    >
      {drafts.length === 0 && (
        <p className="rounded-lg bg-amber-50 px-3 py-2.5 text-sm text-amber-800">
          Your menu is empty, so customers cannot order yet. Add your first dish.
        </p>
      )}
      <ul className="space-y-2">
        {drafts.map((dish, i) => (
          <li key={dish.id ?? `new-${i}`} className="flex items-center gap-2">
            <div className="min-w-0 flex-1">
              <Input
                aria-label={`Dish ${i + 1} name`}
                placeholder="Dish name"
                maxLength={120}
                value={dish.name}
                onChange={(e) => edit(i, { name: e.target.value })}
              />
            </div>
            <div className="w-28">
              <Input
                aria-label={`Dish ${i + 1} price in rupees`}
                placeholder="Price ₹"
                type="number"
                min={0}
                step="0.01"
                value={dish.price}
                onChange={(e) => edit(i, { price: e.target.value })}
              />
            </div>
            <Button
              variant="ghost"
              icon={Trash2}
              aria-label={`Remove ${dish.name || `dish ${i + 1}`}`}
              onClick={() => setDrafts((list) => list.filter((_, j) => j !== i))}
              type="button"
            />
          </li>
        ))}
      </ul>
      <ErrorNote error={error} />
      <div className="flex flex-wrap items-center gap-2">
        <Button type="button" variant="secondary" icon={Plus} onClick={() => setDrafts((list) => [...list, { name: "", price: "" }])}>
          Add dish
        </Button>
        <Button type="submit" disabled={!dirty || problem !== null} loading={saving}>
          Save menu
        </Button>
        {problem && <span className="text-xs text-slate-500">{problem}</span>}
      </div>
    </form>
  );
}
