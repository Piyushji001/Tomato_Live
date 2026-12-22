import { MapPin, ShieldCheck, ShoppingCart } from "lucide-react";
import { Button, Card, ErrorNote } from "../../components/ui";
import { money, shortId } from "../../lib/format";
import type { CartLine } from "./cart";

interface CartCardProps {
  restaurantName: string | null;
  lines: CartLine[];
  total: number;
  customerName: string;
  placing: boolean;
  error: unknown;
  /** Set after a failed attempt: the key the retry will reuse. */
  retryKey: string | null;
  onPlaceOrder: () => void;
}

export function CartCard({ restaurantName, lines, total, customerName, placing, error, retryKey, onPlaceOrder }: CartCardProps) {
  return (
    <Card title="Your cart" subtitle={restaurantName ?? "Add dishes from a menu"} icon={ShoppingCart}>
      {lines.length === 0 ? (
        <div className="flex flex-col items-center py-6 text-center">
          <span className="rounded-full bg-slate-100 p-3">
            <ShoppingCart className="size-5 text-slate-500" />
          </span>
          <p className="mt-3 text-sm font-medium text-slate-900">Your cart is empty</p>
          <p className="mt-1 text-xs text-slate-500">Pick a restaurant and add a few dishes.</p>
        </div>
      ) : (
        <div className="space-y-4">
          <ul className="space-y-2.5">
            {lines.map((line) => (
              <li key={line.item.id} className="flex items-start justify-between gap-3 text-sm">
                <span className="min-w-0 text-slate-700">
                  <span className="font-medium text-slate-900 tabular-nums">{line.quantity} ×</span> {line.item.name}
                </span>
                <span className="shrink-0 font-medium text-slate-900 tabular-nums">{money(line.lineTotal)}</span>
              </li>
            ))}
          </ul>
          <div className="border-t border-slate-100 pt-2">
            {/* The server prices the order from the menu; the order page shows its receipt, including any delivery fee. */}
            <div className="flex items-center justify-between pt-1">
              <span className="text-sm font-semibold text-slate-900">Items total</span>
              <span className="text-lg font-semibold text-slate-900 tabular-nums">{money(total)}</span>
            </div>
          </div>
          <div className="flex items-start gap-2 rounded-lg bg-slate-50 px-3 py-2.5 text-xs text-slate-600">
            <MapPin className="mt-0.5 size-3.5 shrink-0 text-slate-500" />
            <span>
              Delivering to <span className="font-medium text-slate-900">{customerName}</span>&apos;s home
            </span>
          </div>
          <ErrorNote error={error} />
          <Button size="lg" className="w-full" loading={placing} onClick={onPlaceOrder}>
            {retryKey ? "Retry order" : "Place order"} · {money(total)}
          </Button>
          <p className="flex items-start gap-1.5 text-[11px] leading-relaxed text-slate-500">
            <ShieldCheck className="mt-px size-3.5 shrink-0 text-emerald-500" />
            {retryKey ? (
              <span>
                Safe to retry: the same Idempotency-Key{" "}
                <code className="rounded bg-slate-100 px-1 text-slate-700">{shortId(retryKey)}</code> is reused, so you can never be charged
                for two orders.
              </span>
            ) : (
              <span>Every checkout carries an Idempotency-Key, so a retried request never creates a duplicate order.</span>
            )}
          </p>
        </div>
      )}
    </Card>
  );
}
