import { ChevronRight, Receipt } from "lucide-react";
import { Link } from "react-router";
import { Card, EmptyState, ErrorNote, PaymentBadge, Spinner, StatusBadge } from "../../components/ui";
import { api } from "../../lib/api";
import { money, relativeTime, shortId } from "../../lib/format";
import { useNow, usePolling, useRestaurantName } from "../../lib/hooks";
import type { Actor, Order } from "../../lib/types";
import { RestaurantAvatar } from "./RestaurantPicker";

export function OrderHistory({ customer }: { customer: Actor }) {
  const now = useNow(10_000);
  const { data, error, loading } = usePolling(() => api.listOrders(customer.token, { limit: 20 }), 4000, customer.id);
  const orders = data?.orders ?? [];

  return (
    <Card title="Your orders" subtitle="Refreshes every few seconds" icon={Receipt} bodyClassName="p-0">
      {loading && !data ? (
        <div className="flex items-center gap-2 px-5 py-6 text-sm text-slate-500">
          <Spinner /> Loading orders...
        </div>
      ) : error && !data ? (
        <div className="p-5">
          <ErrorNote error={error} />
        </div>
      ) : orders.length === 0 ? (
        <EmptyState icon={Receipt} title="No orders yet" description="Orders you place appear here with their live status." />
      ) : (
        <ul className="divide-y divide-slate-100">
          {orders.map((order) => (
            <OrderRow key={order.id} order={order} token={customer.token} now={now} />
          ))}
        </ul>
      )}
    </Card>
  );
}

function OrderRow({ order, token, now }: { order: Order; token: string; now: number }) {
  const restaurantName = useRestaurantName(order.restaurant_id, token);
  const items = order.items.reduce((sum, i) => sum + i.quantity, 0);
  return (
    <li>
      <Link
        to={`/orders/${order.id}`}
        className="group flex items-center gap-3 px-5 py-3 transition-colors hover:bg-slate-50 focus-visible:bg-slate-50 focus-visible:outline-none"
      >
        <RestaurantAvatar id={order.restaurant_id} name={restaurantName} className="size-9 text-xs" />
        <div className="min-w-0 flex-1">
          <p className="truncate text-sm font-medium text-slate-900">{restaurantName}</p>
          <p className="mt-0.5 text-xs text-slate-500">
            #{shortId(order.id)} · {items} {items === 1 ? "item" : "items"} · {relativeTime(order.created_at, now)}
          </p>
        </div>
        <div className="hidden flex-col items-end gap-1 sm:flex">
          <StatusBadge status={order.status} />
          {order.payment_status !== "PAID" && <PaymentBadge status={order.payment_status} />}
        </div>
        <span className="w-16 text-right text-sm font-semibold text-slate-900 tabular-nums">{money(order.total)}</span>
        <ChevronRight className="size-4 shrink-0 text-slate-300 transition-transform group-hover:translate-x-0.5 group-hover:text-slate-500" />
      </Link>
      <div className="flex gap-1.5 px-5 pb-3 pl-17 sm:hidden">
        <StatusBadge status={order.status} />
        {order.payment_status !== "PAID" && <PaymentBadge status={order.payment_status} />}
      </div>
    </li>
  );
}
