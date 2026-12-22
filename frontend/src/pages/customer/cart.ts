// Cart state for the customer screen. A cart always belongs to exactly one restaurant.
import type { MenuItem } from "../../lib/types";

export interface Cart {
  restaurantId: string | null;
  quantities: Record<string, number>; // menu item id -> quantity
}

export interface CartLine {
  item: MenuItem;
  quantity: number;
  lineTotal: number;
}

export const EMPTY_CART: Cart = { restaurantId: null, quantities: {} };
export const MAX_QUANTITY = 20;

/** Set one item's quantity. Adding from a different restaurant starts a fresh cart. */
export function withQuantity(cart: Cart, restaurantId: string, itemId: string, quantity: number): Cart {
  const base = cart.restaurantId === restaurantId ? cart.quantities : {};
  const quantities = { ...base };
  const clamped = Math.max(0, Math.min(MAX_QUANTITY, quantity));
  if (clamped === 0) delete quantities[itemId];
  else quantities[itemId] = clamped;
  return { restaurantId: Object.keys(quantities).length ? restaurantId : null, quantities };
}

/** Cart lines in menu order (items no longer on the menu are dropped). */
export function cartLines(cart: Cart, menu: MenuItem[]): CartLine[] {
  return menu
    .filter((item) => (cart.quantities[item.id] ?? 0) > 0)
    .map((item) => {
      const quantity = cart.quantities[item.id];
      return { item, quantity, lineTotal: item.price * quantity };
    });
}

export function cartTotal(lines: CartLine[]): number {
  return lines.reduce((sum, line) => sum + line.lineTotal, 0);
}

export function itemCount(cart: Cart): number {
  return Object.values(cart.quantities).reduce((sum, q) => sum + q, 0);
}
