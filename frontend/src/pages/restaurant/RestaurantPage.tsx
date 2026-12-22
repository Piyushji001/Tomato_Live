import { Bike, Check, ChefHat, Clock3, Inbox, PackageCheck, X } from "lucide-react";
import { useEffect, useState, useSyncExternalStore, type ReactNode } from "react";
import { ActorSwitcher, NeedsActor } from "../../components/Layout";
import { Badge, Button, Card, ErrorNote, Input, PageHeader, PaymentBadge, Spinner, Stat, StatusBadge, Switch } from "../../components/ui";
import { api, errorMessage } from "../../lib/api";
import { RestaurantBot, drivers } from "../../lib/autopilot";
import { cx } from "../../lib/cx";
import { itemsSummary, money, relativeTime, shortId } from "../../lib/format";
import { useNow, usePolling } from "../../lib/hooks";
import { useSession } from "../../lib/session";
import { useToast } from "../../lib/toast";
import type { Actor, Order, OrderStatus } from "../../lib/types";
import { MenuEditor } from "./MenuEditor";
import { OrderCard } from "./OrderCard";

export function RestaurantPage() {
  return (
    <div>
      <PageHeader
        eyebrow="Restaurant"
        title="Kitchen board"
        description="Accept paid orders, cook them, and mark them ready. Marking an order ready starts dispatch to the nearest free rider."
        actions={<ActorSwitcher role="restaurant" label="Restaurant" />}
      />
      <NeedsActor role="restaurant">
        <RestaurantConsole />
      </NeedsActor>
    </div>
  );
}

function RestaurantConsole() {
  const { current } = useSession();
  const restaurant = current("restaurant");
  if (!restaurant) return null;
  // Keyed so switching restaurant resets all local state (busy flags, auto-cook).
  return <Board key={restaurant.id} restaurant={restaurant} />;
}

const byCreated = (a: Order, b: Order) => a.created_at.localeCompare(b.created_at);
const byUpdatedDesc = (a: Order, b: Order) => b.updated_at.localeCompare(a.updated_at);

function Board({ restaurant }: { restaurant: Actor }) {
  const { actorById } = useSession();
  const toast = useToast();
  const now = useNow(1000);
  const { data, error, loading, refresh } = usePolling(() => api.listOrders(restaurant.token, { limit: 200 }), 2000, restaurant.id);
  const [busy, setBusy] = useState<string | null>(null);

  const orders = data?.orders ?? [];
  const inStatus = (status: OrderStatus) => orders.filter((o) => o.status === status).sort(byCreated);
  const placed = inStatus("PLACED");
  const preparing = inStatus("ACCEPTED");
  const ready = inStatus("READY");
  const outForDelivery = inStatus("PICKED_UP");
  const completed = orders
    .filter((o) => o.status === "DELIVERED" || o.status === "CANCELLED")
    .sort(byUpdatedDesc)
    .slice(0, 8);
  const customerName = (order: Order) => actorById(order.customer_id)?.name ?? `Customer ${shortId(order.customer_id)}`;

  const move = async (order: Order, status: OrderStatus, success: string, reason?: string) => {
    setBusy(`${order.id}:${status}`);
    try {
      await api.setStatus(restaurant.token, order.id, status, reason);
      toast.push({ tone: "success", title: success, description: `Order #${shortId(order.id)}` });
      await refresh();
    } catch (err) {
      toast.push({ tone: "error", title: "Could not update the order", description: errorMessage(err) });
    } finally {
      setBusy(null);
    }
  };
  const isBusy = (order: Order, status: OrderStatus) => busy === `${order.id}:${status}`;

  return (
    <div className="space-y-6">
      <div className="grid grid-cols-2 gap-4 lg:grid-cols-4">
        <Stat
          label="New orders"
          value={placed.length}
          icon={Inbox}
          tone="slate"
          hint={`${placed.filter((o) => o.payment_status !== "PAID").length} awaiting payment`}
        />
        <Stat label="Preparing" value={preparing.length} icon={ChefHat} tone="amber" hint="In the kitchen" />
        <Stat
          label="Ready for pickup"
          value={ready.length}
          icon={PackageCheck}
          tone="blue"
          hint={`${ready.filter((o) => !o.rider_id).length} finding a rider`}
        />
        <Stat label="Out for delivery" value={outForDelivery.length} icon={Bike} tone="violet" hint="With riders" />
      </div>

      <AutoCook restaurant={restaurant} />

      <ErrorNote error={error} />

      <div className="grid gap-4 md:grid-cols-2 xl:grid-cols-4">
        <Column title="New" count={placed.length} dot="bg-slate-400" loading={loading} empty="No new orders">
          {placed.map((order) => {
            const paid = order.payment_status === "PAID";
            return (
              <OrderCard
                key={order.id}
                order={order}
                customerName={customerName(order)}
                now={now}
                badge={<PaymentBadge status={order.payment_status} />}
                actions={
                  <>
                    <Button
                      size="sm"
                      icon={Check}
                      disabled={!paid}
                      title={paid ? undefined : "Waiting for payment"}
                      loading={isBusy(order, "ACCEPTED")}
                      onClick={() => move(order, "ACCEPTED", "Order accepted")}
                    >
                      Accept
                    </Button>
                    <RejectButton
                      busy={isBusy(order, "CANCELLED")}
                      onConfirm={() => move(order, "CANCELLED", "Order rejected", "Rejected by restaurant")}
                    />
                    {!paid && (
                      <p className="w-full text-[11px] text-slate-500">Waiting for payment. Orders can only be accepted once paid.</p>
                    )}
                  </>
                }
              />
            );
          })}
        </Column>

        <Column title="Preparing" count={preparing.length} dot="bg-amber-400" loading={loading} empty="Nothing cooking">
          {preparing.map((order) => (
            <OrderCard
              key={order.id}
              order={order}
              customerName={customerName(order)}
              now={now}
              actions={
                <Button
                  size="sm"
                  icon={PackageCheck}
                  loading={isBusy(order, "READY")}
                  onClick={() => move(order, "READY", "Marked ready, finding a rider")}
                >
                  Mark ready
                </Button>
              }
            >
              <PrepProgress order={order} now={now} />
            </OrderCard>
          ))}
        </Column>

        <Column title="Ready for pickup" count={ready.length} dot="bg-sky-400" loading={loading} empty="No orders waiting for pickup">
          {ready.map((order) => (
            <OrderCard key={order.id} order={order} customerName={customerName(order)} now={now}>
              {order.rider_id ? (
                <div className="flex items-center gap-2 rounded-md bg-emerald-50 px-2.5 py-1.5 text-xs font-medium text-emerald-700">
                  <Bike className="size-3.5" />
                  <span className="truncate">{actorById(order.rider_id)?.name ?? `Rider ${shortId(order.rider_id)}`} is on the way</span>
                </div>
              ) : (
                <div className="flex items-center gap-2 rounded-md bg-sky-50 px-2.5 py-1.5 text-xs font-medium text-sky-700">
                  <Spinner className="size-3.5 text-sky-500" />
                  <span>Finding a rider…</span>
                  {order.dispatch.attempts > 0 && (
                    <span className="ml-auto text-sky-500 tabular-nums">attempt {order.dispatch.attempts}</span>
                  )}
                </div>
              )}
            </OrderCard>
          ))}
        </Column>

        <Column title="Out for delivery" count={outForDelivery.length} dot="bg-violet-400" loading={loading} empty="No orders on the road">
          {outForDelivery.map((order) => (
            <OrderCard key={order.id} order={order} customerName={customerName(order)} now={now}>
              <div className="flex items-center gap-2 text-xs text-slate-600">
                <Bike className="size-3.5 text-violet-500" />
                <span className="truncate">{actorById(order.rider_id)?.name ?? `Rider ${shortId(order.rider_id)}`}</span>
                <span className="ml-auto shrink-0 text-slate-500">picked up {relativeTime(order.timestamps.picked_up_at, now)}</span>
              </div>
            </OrderCard>
          ))}
        </Column>
      </div>

      <div className="grid items-start gap-6 lg:grid-cols-2">
        <CompletedOrders orders={completed} customerName={customerName} now={now} />
        <MenuEditor restaurant={restaurant} />
      </div>
    </div>
  );
}

function Column({
  title,
  count,
  dot,
  loading,
  empty,
  children,
}: {
  title: string;
  count: number;
  dot: string;
  loading: boolean;
  empty: string;
  children: ReactNode;
}) {
  return (
    <section aria-label={title} className="flex min-w-0 flex-col rounded-xl bg-slate-100/70 p-3 ring-1 ring-slate-200/60">
      <header className="mb-3 flex items-center gap-2 px-1">
        <span className={cx("size-2 rounded-full", dot)} />
        <h2 className="text-sm font-semibold text-slate-900">{title}</h2>
        <span className="ml-auto rounded-full bg-white px-2 py-0.5 text-xs font-medium text-slate-600 tabular-nums ring-1 ring-slate-200">
          {count}
        </span>
      </header>
      <div className="flex flex-1 flex-col gap-3">
        {count > 0 ? (
          children
        ) : (
          <div className="flex min-h-24 items-center justify-center rounded-lg border border-dashed border-slate-300 px-3 text-center text-xs text-slate-500">
            {loading ? <Spinner /> : empty}
          </div>
        )}
      </div>
    </section>
  );
}

function PrepProgress({ order, now }: { order: Order; now: number }) {
  const acceptedAt = order.timestamps.accepted_at ? new Date(order.timestamps.accepted_at).getTime() : now;
  const elapsed = Math.max(0, (now - acceptedAt) / 1000);
  const target = (order.prep_minutes ?? 15) * 60;
  const pct = Math.min(100, (elapsed / target) * 100);
  const overdue = elapsed > target;
  return (
    <div>
      <div className="mb-1.5 flex items-center justify-between text-[11px]">
        <span className="flex items-center gap-1 text-slate-500">
          <Clock3 className="size-3" /> Prep time
        </span>
        <span className={cx("font-medium tabular-nums", overdue ? "text-rose-600" : "text-slate-700")}>
          {mmss(elapsed)} / {Math.round(target / 60)} min
        </span>
      </div>
      <div
        className="h-1.5 overflow-hidden rounded-full bg-slate-100"
        role="progressbar"
        aria-label="Preparation progress"
        aria-valuenow={Math.round(pct)}
        aria-valuemin={0}
        aria-valuemax={100}
      >
        <div
          className={cx("h-full rounded-full transition-[width] duration-1000", overdue ? "bg-rose-500" : "bg-amber-400")}
          style={{ width: `${pct}%` }}
        />
      </div>
    </div>
  );
}

function mmss(totalSeconds: number): string {
  const s = Math.floor(totalSeconds);
  return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}`;
}

/** Two-step reject so one stray click cannot cancel a customer's order. */
function RejectButton({ busy, onConfirm }: { busy: boolean; onConfirm: () => void }) {
  const [armed, setArmed] = useState(false);
  useEffect(() => {
    if (!armed) return;
    const t = window.setTimeout(() => setArmed(false), 4000);
    return () => window.clearTimeout(t);
  }, [armed]);
  return (
    <Button
      size="sm"
      variant="danger"
      icon={X}
      loading={busy}
      onClick={() => {
        if (armed) onConfirm();
        else setArmed(true);
      }}
    >
      {armed ? "Confirm reject" : "Reject"}
    </Button>
  );
}

const DRIVER = "the Restaurant screen";

function AutoCook({ restaurant }: { restaurant: Actor }) {
  const [enabled, setEnabled] = useState(false);
  const [prepSeconds, setPrepSeconds] = useState(8);
  const [lastAction, setLastAction] = useState<string | null>(null);
  // The city autopilot may already be cooking for this restaurant: never run two bots for one kitchen.
  const driver = useSyncExternalStore(drivers.subscribe, () => drivers.ownerOf(restaurant.id));
  const drivenElsewhere = driver !== null && driver !== DRIVER;
  const running = enabled && !drivenElsewhere;

  useEffect(() => {
    if (!running || !drivers.claim(restaurant.id, DRIVER)) return;
    const bot = new RestaurantBot(restaurant, prepSeconds, setLastAction);
    bot.start();
    return () => {
      bot.stop();
      drivers.release(restaurant.id, DRIVER);
    };
  }, [running, restaurant, prepSeconds]);

  return (
    <Card bodyClassName="flex flex-col gap-4 p-4 sm:flex-row sm:items-center sm:justify-between">
      <Switch
        checked={running}
        onChange={setEnabled}
        disabled={drivenElsewhere}
        label="Auto-cook"
        description={
          drivenElsewhere
            ? `This kitchen is currently run by ${driver}. Stop it there to cook from here.`
            : "Accepts every paid order and marks it ready after the prep time, through the same API as the buttons."
        }
      />
      <div className="flex items-center gap-4">
        {running && (
          <span className="hidden max-w-64 truncate text-xs text-slate-500 lg:inline" title={lastAction ?? undefined}>
            {lastAction ?? "Watching for paid orders…"}
          </span>
        )}
        <div className="flex items-center gap-2">
          <label htmlFor="prep-seconds" className="text-xs font-medium whitespace-nowrap text-slate-600">
            Prep time (s)
          </label>
          <div className="w-20">
            <Input
              id="prep-seconds"
              type="number"
              min={2}
              max={120}
              value={prepSeconds}
              onChange={(e) => setPrepSeconds(Math.max(2, Math.min(120, Number(e.target.value) || 2)))}
            />
          </div>
        </div>
      </div>
    </Card>
  );
}

function CompletedOrders({ orders, customerName, now }: { orders: Order[]; customerName: (o: Order) => string; now: number }) {
  return (
    <Card title="Recently completed" subtitle="Latest delivered and cancelled orders" icon={Check} bodyClassName="p-0">
      {orders.length === 0 ? (
        <p className="px-5 py-6 text-center text-sm text-slate-500">
          No completed orders yet. Delivered and cancelled orders show up here.
        </p>
      ) : (
        <ul className="divide-y divide-slate-100">
          {orders.map((order) => (
            <li key={order.id} className="flex items-center gap-4 px-5 py-3">
              <div className="min-w-0 flex-1">
                <div className="flex flex-wrap items-center gap-2">
                  <span className="font-mono text-xs font-semibold text-slate-900">#{shortId(order.id)}</span>
                  <StatusBadge status={order.status} />
                  {order.payment_status === "REFUND_REQUIRED" && <Badge tone="red">Refund due</Badge>}
                </div>
                <p className="mt-1 truncate text-xs text-slate-500">
                  {customerName(order)} · {itemsSummary(order.items)}
                </p>
              </div>
              <div className="shrink-0 text-right">
                <p className="text-sm font-medium text-slate-900 tabular-nums">{money(order.total)}</p>
                <p className="mt-0.5 text-[11px] text-slate-500">{relativeTime(order.updated_at, now)}</p>
              </div>
            </li>
          ))}
        </ul>
      )}
    </Card>
  );
}
