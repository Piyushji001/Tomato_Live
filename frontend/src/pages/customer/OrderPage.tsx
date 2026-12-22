import { ArrowLeft, Bike, CheckCircle2, Clock, CreditCard, MapPinned, Navigation, Receipt, SearchX, XCircle } from "lucide-react";
import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { Link, useParams } from "react-router";
import { MapView, type MapMarker, type MapRoute } from "../../components/MapView";
import { OrderStepper } from "../../components/OrderStepper";
import {
  Badge,
  Button,
  ButtonLink,
  Card,
  EmptyState,
  ErrorNote,
  KeyValue,
  LiveDot,
  PaymentBadge,
  Spinner,
  StatusBadge,
} from "../../components/ui";
import { ApiError, api, errorMessage } from "../../lib/api";
import { ETA_STAGE_LABEL, clock, etaText, km, money, relativeTime, shortId } from "../../lib/format";
import { useNow, useOrderTracking, useRestaurantName } from "../../lib/hooks";
import { useSession } from "../../lib/session";
import { useToast } from "../../lib/toast";
import type { Eta, Order, RiderLocation } from "../../lib/types";
import { EventFeed } from "./EventFeed";
import { SupportChat } from "./SupportChat";

interface OwnedOrderState {
  orderId: string;
  order: Order | null;
  token: string | null;
  error: unknown;
}

/**
 * Load an order with its owner's token. Checkout records order -> customer in the session, so normally
 * this is one request. For links opened from elsewhere (ops dashboard, another tab) we fall back to the
 * selected customer, then the admin, who can see every order.
 */
function useOwnedOrder(orderId: string) {
  const { admin, current, actorById, orderOwners } = useSession();
  const owner = actorById(orderOwners[orderId]);
  const preferred = current("customer");
  const candidates = useMemo(() => {
    const tokens: string[] = [];
    for (const actor of [owner, preferred]) {
      if (actor && !tokens.includes(actor.token)) tokens.push(actor.token);
    }
    if (admin) tokens.push(admin.token);
    return tokens;
  }, [owner, preferred, admin]);
  const candidatesKey = candidates.join("|");
  const candidatesRef = useRef(candidates);
  useEffect(() => {
    candidatesRef.current = candidates;
  });

  const [state, setState] = useState<OwnedOrderState>({ orderId: "", order: null, token: null, error: null });

  useEffect(() => {
    let cancelled = false;
    const load = async () => {
      for (const token of candidatesRef.current) {
        try {
          const order = await api.getOrder(token, orderId);
          if (!cancelled) setState({ orderId, order, token, error: null });
          return;
        } catch (err) {
          if (err instanceof ApiError && err.status === 403) continue; // not this customer's order: try the next one
          if (!cancelled) setState({ orderId, order: null, token: null, error: err });
          return;
        }
      }
      if (!cancelled) {
        setState({
          orderId,
          order: null,
          token: null,
          error: new ApiError(403, "NOT_YOUR_ORDER", "Your account cannot see this order (sign in as ops to view any order)"),
        });
      }
    };
    void load();
    return () => {
      cancelled = true;
    };
  }, [orderId, candidatesKey]);

  const token = state.orderId === orderId ? state.token : null;
  const refresh = useCallback(async () => {
    if (!token) return;
    const order = await api.getOrder(token, orderId);
    setState((s) => (s.orderId === orderId ? { ...s, order } : s));
  }, [orderId, token]);

  const fresh = state.orderId === orderId;
  return { order: fresh ? state.order : null, token, error: fresh ? state.error : null, loading: !fresh, refresh };
}

export function OrderPage() {
  const { orderId = "" } = useParams();
  const { order, token, error, loading, refresh } = useOwnedOrder(orderId);

  return (
    <div>
      <Link to="/customer" className="mb-4 inline-flex items-center gap-1.5 text-sm font-medium text-slate-500 hover:text-slate-900">
        <ArrowLeft className="size-4" /> Back to ordering
      </Link>
      {loading ? (
        <div className="flex items-center gap-2 py-16 text-sm text-slate-500">
          <Spinner /> Loading order...
        </div>
      ) : !order || !token ? (
        <div className="rounded-xl border border-dashed border-slate-300 bg-white">
          <EmptyState
            icon={SearchX}
            title="Order not available"
            description={
              error instanceof ApiError && error.status === 404
                ? "This order does not exist."
                : "None of the accounts signed in on this device can see this order. Sign in as its customer, or as ops to view any order."
            }
            action={<ButtonLink to="/customer">Back to ordering</ButtonLink>}
          />
          {error instanceof ApiError && error.status !== 403 && error.status !== 404 ? <ErrorNote error={error} className="m-5" /> : null}
        </div>
      ) : (
        <OrderTracking key={order.id} order={order} token={token} refresh={refresh} />
      )}
    </div>
  );
}

function OrderTracking({ order, token, refresh }: { order: Order; token: string; refresh: () => Promise<void> }) {
  const { actorById } = useSession();
  const toast = useToast();
  const tracking = useOrderTracking(order.id, token);
  const live = tracking.latest;

  // A status event means timestamps / payment changed: refetch the full order (debounced).
  const statusSignal = live && live.type !== "location" ? `${live.type}:${live.status}:${live.event ?? ""}:${live.ts}` : "";
  useEffect(() => {
    if (!statusSignal) return;
    const t = window.setTimeout(() => void refresh().catch(() => undefined), 250);
    return () => window.clearTimeout(t);
  }, [statusSignal, refresh]);

  const status = live?.status ?? order.status;
  const eta = live?.eta ?? order.eta ?? null;
  const rider = live ? live.rider : (order.rider ?? null);
  const restaurantName = useRestaurantName(order.restaurant_id, token);
  const customerName = actorById(order.customer_id)?.name ?? "Customer";
  const riderName = rider ? (actorById(rider.id)?.name ?? "Your rider") : null;
  const finished = status === "DELIVERED" || status === "CANCELLED";
  const itemCount = order.items.reduce((sum, i) => sum + i.quantity, 0);

  const [cancelling, setCancelling] = useState(false);
  const [confirmingCancel, setConfirmingCancel] = useState(false);
  const cancel = async () => {
    setCancelling(true);
    try {
      await api.setStatus(token, order.id, "CANCELLED", "Cancelled by customer");
    } catch (err) {
      toast.push({ tone: "error", title: "Could not cancel", description: errorMessage(err) });
      return;
    } finally {
      setCancelling(false);
      setConfirmingCancel(false);
    }
    toast.push({ tone: "info", title: "Order cancelled" });
    // The live stream also delivers the change; a failed refresh here is not a failed cancel.
    await refresh().catch(() => undefined);
  };

  return (
    <div className="space-y-6">
      <div className="flex flex-col gap-4 sm:flex-row sm:items-start sm:justify-between">
        <div className="min-w-0">
          <p className="text-xs font-semibold tracking-wider text-brand-600 uppercase">Live order</p>
          <h1 className="mt-1 text-2xl font-semibold tracking-tight text-slate-900">Order #{shortId(order.id)}</h1>
          <p className="mt-1 text-sm text-slate-500">
            {restaurantName} · {itemCount} {itemCount === 1 ? "item" : "items"} · {money(order.total)} · for {customerName}
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <StatusBadge status={status} />
          <PaymentBadge status={order.payment_status} />
          <LiveDot live={tracking.connected} label={tracking.ended ? "Tracking ended" : tracking.connected ? "Live" : "Connecting"} />
          {status === "PLACED" &&
            (confirmingCancel ? (
              <span className="flex items-center gap-2" role="group" aria-label="Confirm cancellation">
                <Button variant="danger" size="sm" icon={XCircle} loading={cancelling} onClick={cancel}>
                  Yes, cancel
                </Button>
                <Button variant="ghost" size="sm" onClick={() => setConfirmingCancel(false)} disabled={cancelling}>
                  Keep order
                </Button>
              </span>
            ) : (
              <Button variant="danger" size="sm" icon={XCircle} onClick={() => setConfirmingCancel(true)}>
                Cancel order
              </Button>
            ))}
        </div>
      </div>

      <div className="grid gap-6 lg:grid-cols-3">
        <div className="space-y-6 lg:col-span-2">
          <EtaHero order={order} status={status} eta={eta} riderName={riderName} />
          <TrackingMap order={order} status={status} rider={rider} restaurantName={restaurantName} customerName={customerName} />
          <EventFeed orderId={order.id} tracking={tracking} />
        </div>
        <div className="space-y-6">
          {/* Never offer to charge for a cancelled order. */}
          {status !== "CANCELLED" && (order.payment_status === "PENDING" || order.payment_status === "FAILED") && (
            <PaymentCard order={order} token={token} refresh={refresh} />
          )}
          {rider && riderName && !finished && <RiderCard rider={rider} eta={eta} name={riderName} />}
          <ItemsCard order={order} />
          <SupportChat orderId={order.id} token={token} />
        </div>
      </div>
    </div>
  );
}

function EtaHero({ order, status, eta, riderName }: { order: Order; status: Order["status"]; eta: Eta | null; riderName: string | null }) {
  const delay = order.delay;
  let headline: ReactNode;
  if (status === "DELIVERED") {
    headline = (
      <div className="flex items-center gap-4">
        <span className="flex size-12 items-center justify-center rounded-full bg-emerald-50 text-emerald-600 ring-1 ring-emerald-100">
          <CheckCircle2 className="size-6" />
        </span>
        <div>
          <p className="text-2xl font-semibold tracking-tight text-slate-900">Delivered</p>
          <p className="text-sm text-slate-500">
            {riderName ? `${riderName} delivered it` : "Arrived"} at {clock(order.timestamps.delivered_at)}. Enjoy your meal!
          </p>
        </div>
      </div>
    );
  } else if (status === "CANCELLED") {
    headline = (
      <div className="flex items-center gap-4">
        <span className="flex size-12 items-center justify-center rounded-full bg-rose-50 text-rose-600 ring-1 ring-rose-100">
          <XCircle className="size-6" />
        </span>
        <div>
          <p className="text-2xl font-semibold tracking-tight text-slate-900">Order cancelled</p>
          <p className="text-sm text-slate-500">
            {order.cancel_reason ?? "This order was cancelled."}
            {order.payment_status === "REFUND_REQUIRED" ? " A refund is on its way." : ""}
          </p>
        </div>
      </div>
    );
  } else {
    headline = (
      <div className="flex flex-wrap items-end justify-between gap-4">
        <div>
          <p className="text-xs font-medium text-slate-500">Estimated arrival</p>
          <p className="mt-1 text-4xl font-semibold tracking-tight text-slate-900 tabular-nums">{etaText(eta?.seconds)}</p>
          <p className="mt-1 text-sm text-slate-500">
            {eta?.at ? `Around ${clock(eta.at)}` : "Calculating"} · {ETA_STAGE_LABEL[eta?.stage ?? ""] ?? "In progress"}
          </p>
        </div>
        <div className="flex flex-wrap gap-2">
          {eta?.distance_km != null && (
            <Badge tone="violet">
              <Navigation className="size-3" /> {km(eta.distance_km)} to go
            </Badge>
          )}
          {order.promised_at && (
            <Badge tone="slate">
              <Clock className="size-3" /> Promised by {clock(order.promised_at)}
            </Badge>
          )}
          {delay?.is_late && (
            <Badge tone="amber">
              {delay.label}
              {delay.minutes_late != null ? ` · ${Math.round(delay.minutes_late)} min late` : ""}
            </Badge>
          )}
        </div>
      </div>
    );
  }
  return (
    <Card>
      {headline}
      <div className="mt-6 border-t border-slate-100 pt-5">
        <OrderStepper status={status} timestamps={order.timestamps} />
      </div>
    </Card>
  );
}

function TrackingMap({
  order,
  status,
  rider,
  restaurantName,
  customerName,
}: {
  order: Order;
  status: Order["status"];
  rider: RiderLocation | null;
  restaurantName: string;
  customerName: string;
}) {
  const markers: MapMarker[] = [
    { id: "pickup", position: order.pickup, kind: "restaurant", label: restaurantName },
    { id: "dropoff", position: order.dropoff, kind: "home", label: `${customerName}'s home` },
  ];
  const routes: MapRoute[] = [{ from: order.pickup, to: order.dropoff, color: "#cbd5e1" }];
  const activeRider = rider && (status === "READY" || status === "PICKED_UP") ? rider : null;
  if (activeRider) {
    markers.push({
      id: `rider-${activeRider.id}`,
      position: activeRider,
      kind: activeRider.online ? "rider-busy" : "rider-offline",
      label: "Your rider",
      highlight: true,
    });
    routes.push({ from: activeRider, to: status === "PICKED_UP" ? order.dropoff : order.pickup, color: "#7c3aed", dashed: true });
  }
  return (
    <Card
      title="Live map"
      subtitle={activeRider ? "Your rider's position updates every few seconds" : "Restaurant and delivery address"}
      icon={MapPinned}
      bodyClassName="p-3"
      actions={
        <div className="hidden items-center gap-3 text-xs text-slate-500 sm:flex">
          <span className="flex items-center gap-1.5">
            <span className="size-2 rounded-full bg-brand-500" /> Restaurant
          </span>
          <span className="flex items-center gap-1.5">
            <span className="size-2 rounded-full bg-slate-900" /> Home
          </span>
          <span className="flex items-center gap-1.5">
            <span className="size-2 rounded-full bg-violet-600" /> Rider
          </span>
        </div>
      }
    >
      <MapView
        markers={markers}
        routes={routes}
        fitKey={`${order.id}:${activeRider ? "rider" : "static"}:${status}`}
        className="h-80 sm:h-96"
      />
    </Card>
  );
}

function PaymentCard({ order, token, refresh }: { order: Order; token: string; refresh: () => Promise<void> }) {
  const toast = useToast();
  const [paying, setPaying] = useState(false);
  const [error, setError] = useState<unknown>(null);

  const pay = async () => {
    setPaying(true);
    setError(null);
    try {
      await api.mockPay(token, order.id);
      await refresh();
      toast.push({ tone: "success", title: "Payment confirmed", description: "The restaurant can now accept your order." });
    } catch (err) {
      setError(err);
    } finally {
      setPaying(false);
    }
  };

  if (order.payment_status !== "PENDING") {
    return (
      <Card title="Payment" icon={CreditCard}>
        <div className="flex items-center justify-between gap-3">
          <PaymentBadge status={order.payment_status} />
          <span className="text-sm font-semibold text-slate-900 tabular-nums">{money(order.total)}</span>
        </div>
      </Card>
    );
  }
  return (
    <Card title="Complete payment" icon={CreditCard} className="ring-1 ring-amber-200">
      <p className="text-sm text-slate-600">The restaurant can only accept your order once the payment provider confirms it.</p>
      <ErrorNote error={error} className="mt-3" />
      <Button size="lg" className="mt-4 w-full" loading={paying} onClick={pay}>
        Pay {money(order.total)}
      </Button>
      <p className="mt-2 text-[11px] text-slate-500">Mock provider: sends a signed, verified webhook to /api/payments/webhook.</p>
    </Card>
  );
}

function RiderCard({ rider, eta, name }: { rider: RiderLocation; eta: Eta | null; name: string }) {
  const now = useNow(5000);
  return (
    <Card title="Your rider" icon={Bike}>
      <div className="flex items-center gap-3">
        <span className="flex size-10 items-center justify-center rounded-full bg-violet-50 text-violet-600 ring-1 ring-violet-100">
          <Bike className="size-5" />
        </span>
        <div className="min-w-0 flex-1">
          <p className="truncate text-sm font-semibold text-slate-900">{name}</p>
          <LiveDot live={rider.online} label={rider.online ? "Online" : "Signal lost"} />
        </div>
      </div>
      <div className="mt-3 border-t border-slate-100 pt-2">
        <KeyValue label="Distance to next stop" value={km(eta?.distance_km)} />
        <KeyValue label="Speed" value={rider.speed_kmph != null ? `${Math.round(rider.speed_kmph)} km/h` : "-"} />
        <KeyValue label="Last update" value={relativeTime(rider.last_seen_at, now)} />
      </div>
    </Card>
  );
}

function ItemsCard({ order }: { order: Order }) {
  return (
    <Card title="Order summary" icon={Receipt}>
      <ul className="space-y-2">
        {order.items.map((item, i) => (
          <li key={`${item.item_id ?? item.name}-${i}`} className="flex items-start justify-between gap-3 text-sm">
            <span className="text-slate-700">
              <span className="font-medium text-slate-900 tabular-nums">{item.quantity} ×</span> {item.name}
            </span>
            <span className="shrink-0 font-medium text-slate-900 tabular-nums">{money(item.line_total)}</span>
          </li>
        ))}
      </ul>
      <div className="mt-3 border-t border-slate-100 pt-2">
        <KeyValue label="Subtotal" value={money(order.subtotal)} />
        <KeyValue label="Delivery fee" value={order.delivery_fee > 0 ? money(order.delivery_fee) : "Free"} />
      </div>
      <div className="mt-1 flex items-center justify-between border-t border-slate-100 pt-3">
        <span className="text-sm font-semibold text-slate-900">Total</span>
        <span className="text-base font-semibold text-slate-900 tabular-nums">{money(order.total)}</span>
      </div>
    </Card>
  );
}
