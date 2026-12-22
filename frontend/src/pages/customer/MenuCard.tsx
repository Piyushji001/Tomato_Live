import { Minus, Plus, UtensilsCrossed } from "lucide-react";
import { useEffect, useRef } from "react";
import { Button, Card, EmptyState } from "../../components/ui";
import { money } from "../../lib/format";
import type { Restaurant } from "../../lib/types";
import { MAX_QUANTITY } from "./cart";
import { RestaurantAvatar } from "./RestaurantPicker";

/** "Add" turns into a -/+ stepper. Focus follows the swap so keyboard users never land on <body>. */
function QuantityStepper({ name, quantity, onChange }: { name: string; quantity: number; onChange: (q: number) => void }) {
  const addRef = useRef<HTMLButtonElement>(null);
  const plusRef = useRef<HTMLButtonElement>(null);
  const focusAfterSwap = useRef<"add" | "plus" | null>(null);

  useEffect(() => {
    const target = focusAfterSwap.current === "plus" ? plusRef.current : focusAfterSwap.current === "add" ? addRef.current : null;
    target?.focus();
    focusAfterSwap.current = null;
  }, [quantity]);

  const change = (next: number) => {
    if (quantity === 0 && next > 0) focusAfterSwap.current = "plus";
    if (quantity > 0 && next === 0) focusAfterSwap.current = "add";
    onChange(next);
  };

  if (quantity === 0) {
    return (
      <Button ref={addRef} variant="secondary" size="sm" icon={Plus} onClick={() => change(1)} aria-label={`Add ${name}`}>
        Add
      </Button>
    );
  }
  return (
    <div className="inline-flex h-8 items-center rounded-lg bg-brand-600 text-white shadow-sm">
      <button
        type="button"
        onClick={() => change(quantity - 1)}
        aria-label={`Remove one ${name}`}
        className="flex h-full w-8 items-center justify-center rounded-l-lg hover:bg-brand-700"
      >
        <Minus className="size-3.5" aria-hidden />
      </button>
      <span className="min-w-6 text-center text-sm font-semibold tabular-nums" aria-live="polite">
        {quantity}
      </span>
      <button
        ref={plusRef}
        type="button"
        onClick={() => change(quantity + 1)}
        disabled={quantity >= MAX_QUANTITY}
        aria-label={`Add one more ${name}`}
        className="flex h-full w-8 items-center justify-center rounded-r-lg hover:bg-brand-700 disabled:opacity-50"
      >
        <Plus className="size-3.5" aria-hidden />
      </button>
    </div>
  );
}

interface MenuCardProps {
  restaurant: Restaurant;
  name: string;
  quantityOf: (itemId: string) => number;
  onChange: (itemId: string, quantity: number) => void;
}

export function MenuCard({ restaurant, name, quantityOf, onChange }: MenuCardProps) {
  return (
    <Card
      title={
        <span className="flex items-center gap-3">
          <RestaurantAvatar id={restaurant.id} name={name} className="size-8 text-xs" />
          {name}
        </span>
      }
      subtitle="Prices come from the restaurant's menu; the server computes your total."
    >
      {restaurant.menu.length === 0 ? (
        <EmptyState icon={UtensilsCrossed} title="No dishes yet" description="This restaurant has not published a menu." />
      ) : (
        <ul className="-my-2 divide-y divide-slate-100">
          {restaurant.menu.map((item) => (
            <li key={item.id} className="flex items-center justify-between gap-4 py-3">
              <div className="min-w-0">
                <p className="truncate text-sm font-medium text-slate-900">{item.name}</p>
                <p className="mt-0.5 text-sm text-slate-500 tabular-nums">{money(item.price)}</p>
              </div>
              <QuantityStepper name={item.name} quantity={quantityOf(item.id)} onChange={(q) => onChange(item.id, q)} />
            </li>
          ))}
        </ul>
      )}
    </Card>
  );
}
