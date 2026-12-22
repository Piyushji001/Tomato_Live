// Form state for the menu editor: prices stay strings while typing.
import type { MenuItem } from "../../lib/types";

export interface DishDraft {
  id?: string;
  name: string;
  price: string;
}

export function toDrafts(menu: MenuItem[]): DishDraft[] {
  return menu.map((m) => ({ id: m.id, name: m.name, price: String(m.price) }));
}

/** Why the menu cannot be saved yet, or null when it is valid. Mirrors the server's validation. */
export function menuProblem(drafts: DishDraft[]): string | null {
  const names = drafts.map((d) => d.name.trim().toLowerCase());
  if (names.includes("")) return "Every dish needs a name";
  if (new Set(names).size !== names.length) return "Dish names must be different";
  if (drafts.some((d) => d.price.trim() === "" || !(Number(d.price) >= 0))) return "Every dish needs a price";
  return null;
}

export function toMenuItems(drafts: DishDraft[]): { id?: string; name: string; price: number }[] {
  return drafts.map((d) => ({ ...(d.id ? { id: d.id } : {}), name: d.name.trim(), price: Number(d.price) }));
}
