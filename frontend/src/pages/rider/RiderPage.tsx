import { BellRing, Bike, Bot, Check, Gauge, MapPin, Navigation, PackageCheck, Power, Store, X } from "lucide-react";
import { useEffect, useRef, useState, useSyncExternalStore } from "react";
import { ActorSwitcher, NeedsActor } from "../../components/Layout";
import { MapView, type MapMarker, type MapRoute } from "../../components/MapView";
import { Badge, Button, Card, CountdownRing, EmptyState, ErrorNote, PageHeader, Stat, StatusBadge, Switch } from "../../components/ui";
import { ApiError, api, errorMessage } from "../../lib/api";
import { DEFAULT_RIDER_OPTIONS, RiderBot, drivers, type RiderBotState, type RiderPhase } from "../../lib/autopilot";
import { cx } from "../../lib/cx";
import { itemsSummary, km, money, relativeTime, shortId } from "../../lib/format";
import { haversineKm } from "../../lib/geo";
import { useNow, usePolling } from "../../lib/hooks";
import { useSession } from "../../lib/session";
import { useToast } from "../../lib/toast";
import type { Actor, LatLng, Offer, Order } from "../../lib/types";

const DRIVER = "the Rider app screen";
const DELIVERED_LIST_LIMIT = 200;

const PHASE_LABEL: Record<RiderPhase, string> = {
  idle: "Looking for offers",
  to_pickup: "Riding to the restaurant",
  to_dropoff: "Riding to the customer",
};

export function RiderPage() {
  return (
    <div>
      <PageHeader
        eyebrow="Rider"
        title="Rider app"
        description="Stay online to receive offers. Each offer is reserved for you for a short window (30 s by default), then moves to the next nearest free rider."
        actions={<ActorSwitcher role="rider" label="Rider" />}
      />
      <NeedsActor role="rider">
        <SelectedRider />
      </NeedsActor>
    </div>
  );
}

function SelectedRider() {
  const { current } = useSession();
  const rider = current("rider");
  if (!rider) return null;
  // Keyed so switching rider stops the autopilot and resets all local state.
  return <RiderConsole key={rider.id} rider={rider} />;
}

/** Where the rider is heading next for an active order. */
function nextStop(order: Order): LatLng {
  return order.status === "PICKED_UP" ? order.dropoff : order.pickup;
}

function RiderConsole({ rider }: { rider: Actor }) {
  const { actorById } = useSession();
  const toast = useToast();
  const now = useNow(500);

  const status = usePolling(() => api.rider(rider.token, rider.id), 2000, rider.id);
  const offers = usePolling(() => api.offers(rider.token, rider.id), 1500, rider.id);
  const delivered = usePolling(() => api.listOrders(rider.token, { status: "DELIVERED", limit: DELIVERED_LIST_LIMIT }), 5000, rider.id);
  const deliveredCount = delivered.data
    ? `${delivered.data.orders.length}${delivered.data.orders.length >= DELIVERED_LIST_LIMIT ? "+" : ""}`
    : "-";
  const activeIds = (status.data?.active_orders ?? []).map((o) => o.id);
  const activeKey = activeIds.join(",");
  const active = usePolling(
    activeIds.length ? () => Promise.all(activeIds.map((id) => api.getOrder(rider.token, id))) : null,
    2000,
    `${rider.id}:${activeKey}`,
  );
  const activeOrders = (active.data ?? []).filter((o) => o.status === "READY" || o.status === "PICKED_UP");
  const pendingOffers = offers.data?.offers ?? [];

  const [autopilot, setAutopilot] = useState(false);
  // Another bot (the city autopilot) may already be driving this rider: never run two at once.
  const driver = useSyncExternalStore(drivers.subscribe, () => drivers.ownerOf(rider.id));
  const drivenElsewhere = driver !== null && driver !== DRIVER;
  const driving = autopilot && !drivenElsewhere;
  const [speed, setSpeed] = useState(DEFAULT_RIDER_OPTIONS.speedKmph);
  const [bot, setBot] = useState<RiderBotState | null>(null);
  const [busy, setBusy] = useState<string | null>(null);

  const apiLocation = status.data?.location;
  const apiPosition: LatLng = apiLocation ? { lat: apiLocation.lat, lng: apiLocation.lng } : { lat: rider.lat, lng: rider.lng };
  const botState = driving ? bot : null;
  const position = botState?.position ?? apiPosition;

  // The autopilot starts from the latest known position and picks up any delivery already in progress.
  const latest = useRef({ position: apiPosition, orders: activeOrders, speed });
  useEffect(() => {
    latest.current = { position: apiPosition, orders: activeOrders, speed };
  });
  const botRef = useRef<RiderBot | null>(null);
  useEffect(() => {
    if (!driving || !drivers.claim(rider.id, DRIVER)) return;
    const start = latest.current;
    const instance = new RiderBot(rider, { ...DEFAULT_RIDER_OPTIONS, speedKmph: start.speed }, setBot, start.position);
    for (const inFlight of start.orders) instance.resumeOrder(inFlight);
    botRef.current = instance;
    instance.start();
    return () => {
      instance.stop();
      botRef.current = null;
      drivers.release(rider.id, DRIVER);
    };
  }, [driving, rider]);
  useEffect(() => {
    botRef.current?.setOptions({ speedKmph: speed });
  }, [speed]);

  // Deliveries made by the autopilot should show up in the "Delivered" count straight away.
  const botDelivered = botState?.delivered ?? 0;
  const refreshDelivered = delivered.refresh;
  useEffect(() => {
    if (botDelivered > 0) void refreshDelivered();
  }, [botDelivered, refreshDelivered]);

  const restaurantName = (id: string) => actorById(id)?.name ?? `Restaurant ${shortId(id)}`;
  const customerName = (id: string) => actorById(id)?.name ?? `Customer ${shortId(id)}`;

  const refreshAll = async () => {
    await Promise.all([status.refresh(), offers.refresh()]);
  };

  const goOnline = async () => {
    setBusy("ping");
    try {
      await api.ping(rider.token, rider.id, apiPosition);
      toast.push({ tone: "success", title: "You're online", description: "Location sent. New orders nearby will be offered to you." });
      await status.refresh();
    } catch (err) {
      toast.push({ tone: "error", title: "Could not send location", description: errorMessage(err) });
    } finally {
      setBusy(null);
    }
  };

  const accept = async (offer: Offer) => {
    setBusy(`accept:${offer.offer_id}`);
    try {
      await api.acceptOffer(rider.token, rider.id, offer.offer_id);
      toast.push({ tone: "success", title: "Order accepted", description: `Head to ${restaurantName(offer.restaurant_id)} for pickup.` });
    } catch (err) {
      if (err instanceof ApiError && (err.status === 409 || err.status === 404)) {
        toast.push({ tone: "info", title: "Offer expired", description: "It has moved to another rider." });
      } else {
        toast.push({ tone: "error", title: "Could not accept the offer", description: errorMessage(err) });
      }
    } finally {
      setBusy(null);
      await refreshAll();
    }
  };

  const decline = async (offer: Offer) => {
    setBusy(`decline:${offer.offer_id}`);
    try {
      await api.rejectOffer(rider.token, rider.id, offer.offer_id);
      toast.push({ tone: "info", title: "Offer declined", description: "It is moving to the next nearest rider." });
    } catch (err) {
      toast.push({ tone: "info", title: "Offer no longer available", description: errorMessage(err) });
    } finally {
      setBusy(null);
      await refreshAll();
    }
  };

  const advance = async (order: Order) => {
    const next = order.status === "READY" ? "PICKED_UP" : "DELIVERED";
    setBusy(`advance:${order.id}`);
    try {
      await api.setStatus(rider.token, order.id, next);
      toast.push({
        tone: "success",
        title: next === "PICKED_UP" ? "Pickup confirmed" : "Delivered",
        description:
          next === "PICKED_UP" ? `Now head to ${customerName(order.customer_id)}.` : "Great job. The slot is free for the next order.",
      });
    } catch (err) {
      toast.push({ tone: "error", title: "Could not update the delivery", description: errorMessage(err) });
    } finally {
      setBusy(null);
      await Promise.all([status.refresh(), active.refresh(), delivered.refresh()]);
    }
  };

  // Map: the rider, each active delivery (restaurant + customer) and each pending offer's trip.
  const target = botState?.target ?? (activeOrders[0] ? nextStop(activeOrders[0]) : null);
  const markers: MapMarker[] = [
    ...activeOrders.flatMap((o): MapMarker[] => [
      { id: `pickup-${o.id}`, position: o.pickup, kind: "restaurant", label: restaurantName(o.restaurant_id) },
      { id: `drop-${o.id}`, position: o.dropoff, kind: "home", label: customerName(o.customer_id) },
    ]),
    ...pendingOffers.flatMap((of): MapMarker[] => [
      { id: `offer-pickup-${of.offer_id}`, position: of.pickup, kind: "restaurant", label: `Offer: ${restaurantName(of.restaurant_id)}` },
      { id: `offer-drop-${of.offer_id}`, position: of.dropoff, kind: "home", label: "Offer drop-off" },
    ]),
    { id: `rider-${rider.id}`, position, kind: activeOrders.length ? "rider-busy" : "rider", label: rider.name, highlight: true },
  ];
  const routes: MapRoute[] = [
    ...activeOrders.map((o): MapRoute => ({ from: o.pickup, to: o.dropoff, color: "#94a3b8" })),
    ...pendingOffers.map((of): MapRoute => ({ from: of.pickup, to: of.dropoff, color: "#fda4af" })),
    ...(target ? [{ from: position, to: target, color: "#e23744", dashed: true }] : []),
  ];

  const capacity = status.data?.capacity ?? rider.capacity ?? 2;
  const slotsUsed = status.data?.slots_used ?? 0;
  const online = status.data?.online ?? false;
  const manualDisabled = autopilot || drivenElsewhere; // never race a bot that is driving this rider

  return (
    <div className="space-y-6">
      <div className="grid grid-cols-2 gap-4 lg:grid-cols-4">
        <Stat
          label="Status"
          value={online ? "Online" : "Offline"}
          icon={Power}
          tone={online ? "green" : "slate"}
          hint={apiLocation?.last_seen_at ? `Last ping ${relativeTime(apiLocation.last_seen_at, now)}` : "No location yet"}
        />
        <Stat
          label="Capacity"
          value={`${slotsUsed}/${capacity}`}
          icon={Gauge}
          tone="violet"
          hint={<SlotBar used={slotsUsed} capacity={capacity} />}
        />
        <Stat label="Delivered" value={deliveredCount} icon={PackageCheck} tone="green" hint="Completed deliveries" />
        <Stat
          label="Next stop"
          value={target ? km(haversineKm(position, target)) : "-"}
          icon={Navigation}
          tone="brand"
          hint={
            activeOrders[0]
              ? activeOrders[0].status === "PICKED_UP"
                ? customerName(activeOrders[0].customer_id)
                : restaurantName(activeOrders[0].restaurant_id)
              : "No active delivery"
          }
        />
      </div>

      <ErrorNote error={status.error} />

      <div className="grid gap-6 lg:grid-cols-5">
        <div className="space-y-6 lg:col-span-2">
          <Card title="Autopilot" icon={Bot}>
            <div className="space-y-4">
              <Switch
                checked={driving}
                onChange={setAutopilot}
                disabled={drivenElsewhere}
                label="Drive automatically"
                description={
                  drivenElsewhere
                    ? `This rider is currently driven by ${driver}. Stop it there to drive from here.`
                    : "Accepts offers, rides to the restaurant, confirms pickup, rides to the customer and confirms delivery, all through the real API. Location is sent every 2 s."
                }
              />
              <div>
                <div className="mb-1.5 flex items-center justify-between text-xs">
                  <label htmlFor="speed" className="font-medium text-slate-600">
                    Simulated speed
                  </label>
                  <span className="font-semibold text-slate-900 tabular-nums">{speed} km/h</span>
                </div>
                <input
                  id="speed"
                  type="range"
                  min={20}
                  max={120}
                  step={10}
                  value={speed}
                  onChange={(e) => setSpeed(Number(e.target.value))}
                  className="w-full cursor-pointer rounded-full accent-brand-500 focus-visible:outline-2 focus-visible:outline-offset-4 focus-visible:outline-brand-500"
                />
              </div>
              {botState ? (
                <div className="rounded-lg bg-slate-50 p-3 text-xs">
                  <div className="flex items-center gap-2">
                    <Badge tone={botState.phase === "idle" ? "slate" : "violet"} dot>
                      {PHASE_LABEL[botState.phase]}
                    </Badge>
                    {botState.delivered > 0 && <span className="text-slate-500">{botState.delivered} delivered this session</span>}
                  </div>
                  <p className="mt-2 text-slate-600">{botState.lastAction}</p>
                  {botState.lastError && <p className="mt-1 break-words text-rose-600">{botState.lastError}</p>}
                </div>
              ) : (
                <Button variant="secondary" icon={Power} loading={busy === "ping"} onClick={goOnline} className="w-full">
                  {online ? "Send location ping" : "Go online"}
                </Button>
              )}
            </div>
          </Card>

          <Card
            title="Incoming offers"
            subtitle="Reserved for you until the countdown ends, then offered to the next nearest rider."
            icon={BellRing}
            actions={pendingOffers.length > 0 ? <Badge tone="brand">{pendingOffers.length}</Badge> : undefined}
            bodyClassName={pendingOffers.length ? "space-y-3 p-4" : "p-0"}
          >
            {pendingOffers.length === 0 ? (
              <EmptyState
                icon={BellRing}
                title="No offers right now"
                description={
                  online
                    ? "Stay online. Ready orders nearby go to the closest free rider."
                    : "You are offline. Go online (or turn on autopilot) to receive offers."
                }
              />
            ) : (
              <>
                {manualDisabled && (
                  <p className="text-xs text-slate-500">
                    Autopilot accepts offers up to the rider's capacity (batched ones share the route), collects every pickup, then delivers
                    nearest first. Offers beyond capacity are declined so they move on at once.
                  </p>
                )}
                {pendingOffers.map((offer) => (
                  <OfferCard
                    key={offer.offer_id}
                    offer={offer}
                    now={now}
                    restaurant={restaurantName(offer.restaurant_id)}
                    distanceKm={offer.distance_km ?? haversineKm(position, offer.pickup)}
                    disabled={manualDisabled}
                    accepting={busy === `accept:${offer.offer_id}`}
                    declining={busy === `decline:${offer.offer_id}`}
                    onAccept={() => accept(offer)}
                    onDecline={() => decline(offer)}
                  />
                ))}
              </>
            )}
          </Card>

          <Card title="Active deliveries" icon={Bike} bodyClassName={activeOrders.length ? "space-y-3 p-4" : "p-0"}>
            {activeOrders.length === 0 ? (
              <EmptyState icon={Bike} title="No active deliveries" description="Accept an offer to start a delivery." />
            ) : (
              activeOrders.map((order) => (
                <DeliveryCard
                  key={order.id}
                  order={order}
                  position={position}
                  restaurant={restaurantName(order.restaurant_id)}
                  customer={customerName(order.customer_id)}
                  disabled={manualDisabled}
                  busy={busy === `advance:${order.id}`}
                  onAdvance={() => advance(order)}
                />
              ))
            )}
            {manualDisabled && activeOrders.length > 0 && <p className="text-xs text-slate-500">Autopilot is handling this delivery.</p>}
          </Card>
        </div>

        <div className="lg:col-span-3">
          <Card
            title="Live map"
            subtitle={`${position.lat.toFixed(5)}, ${position.lng.toFixed(5)}`}
            icon={MapPin}
            bodyClassName="p-3"
            className="lg:sticky lg:top-6"
          >
            {/* Re-fits whenever the set of stops changes (not on every location ping). */}
            <MapView markers={markers} routes={routes} className="h-80 lg:h-[560px]" />
          </Card>
        </div>
      </div>
    </div>
  );
}

function SlotBar({ used, capacity }: { used: number; capacity: number }) {
  return (
    <span className="mt-1 flex gap-1" role="img" aria-label={`${used} of ${capacity} slots in use`}>
      {Array.from({ length: capacity }, (_, i) => (
        <span key={i} className={cx("h-1.5 flex-1 rounded-full", i < used ? "bg-violet-500" : "bg-slate-200")} />
      ))}
    </span>
  );
}

function OfferCard({
  offer,
  now,
  restaurant,
  distanceKm,
  disabled,
  accepting,
  declining,
  onAccept,
  onDecline,
}: {
  offer: Offer;
  now: number;
  restaurant: string;
  distanceKm: number;
  disabled: boolean;
  accepting: boolean;
  declining: boolean;
  onAccept: () => void;
  onDecline: () => void;
}) {
  const secondsLeft = (new Date(offer.expires_at).getTime() - now) / 1000;
  // The server decides the window (OFFER_TIMEOUT_SECONDS); offers are polled within ~1.5 s of creation,
  // so the time left when this card first renders is the full window.
  const [windowSeconds] = useState(() => Math.max(1, Math.ceil(offer.expires_in_seconds)));
  const expired = secondsLeft <= 0;
  return (
    <article
      aria-label={`Offer from ${restaurant}`}
      className={cx(
        "rounded-lg border p-3.5 transition-opacity",
        expired ? "border-slate-200 opacity-60" : "border-brand-200 bg-brand-50/40",
      )}
    >
      <div className="flex items-start gap-3">
        <CountdownRing secondsLeft={secondsLeft} total={windowSeconds} />
        <div className="min-w-0 flex-1">
          <div className="flex items-center gap-2">
            <p className="truncate text-sm font-semibold text-slate-900">{restaurant}</p>
            {offer.batched_with && <Badge tone="violet">Batched</Badge>}
          </div>
          <p className="mt-0.5 text-xs text-slate-500">
            Pickup {km(distanceKm)} away · trip {km(haversineKm(offer.pickup, offer.dropoff))} · {money(offer.total)}
          </p>
          <p className="mt-0.5 font-mono text-[11px] text-slate-500">#{shortId(offer.order_id)}</p>
        </div>
      </div>
      <div className="mt-3 flex gap-2">
        <Button size="sm" icon={Check} className="flex-1" disabled={disabled || expired} loading={accepting} onClick={onAccept}>
          Accept
        </Button>
        <Button
          size="sm"
          variant="secondary"
          icon={X}
          className="flex-1"
          disabled={disabled || expired}
          loading={declining}
          onClick={onDecline}
        >
          Decline
        </Button>
      </div>
    </article>
  );
}

function DeliveryCard({
  order,
  position,
  restaurant,
  customer,
  disabled,
  busy,
  onAdvance,
}: {
  order: Order;
  position: LatLng;
  restaurant: string;
  customer: string;
  disabled: boolean;
  busy: boolean;
  onAdvance: () => void;
}) {
  const pickedUp = order.status === "PICKED_UP";
  return (
    <article aria-label={`Delivery ${shortId(order.id)}`} className="rounded-lg border border-slate-200 p-3.5">
      <div className="flex items-center justify-between gap-2">
        <span className="font-mono text-xs font-semibold text-slate-900">#{shortId(order.id)}</span>
        <StatusBadge status={order.status} />
      </div>
      <ol className="mt-3 space-y-2.5 text-sm">
        <Step
          icon={Store}
          done={pickedUp}
          title={`Pick up at ${restaurant}`}
          detail={pickedUp ? "Picked up" : `${km(haversineKm(position, order.pickup))} away`}
        />
        <Step
          icon={MapPin}
          done={false}
          title={`Deliver to ${customer}`}
          detail={`${km(haversineKm(pickedUp ? position : order.pickup, order.dropoff))} ${pickedUp ? "away" : "from the restaurant"}`}
        />
      </ol>
      <p className="mt-3 line-clamp-2 text-xs text-slate-500">
        {itemsSummary(order.items)} · {money(order.total)} paid online
      </p>
      <Button
        size="sm"
        className="mt-3 w-full"
        icon={pickedUp ? Check : PackageCheck}
        disabled={disabled}
        loading={busy}
        onClick={onAdvance}
      >
        {pickedUp ? "Confirm delivery" : "Confirm pickup"}
      </Button>
    </article>
  );
}

function Step({ icon: Icon, done, title, detail }: { icon: typeof Store; done: boolean; title: string; detail: string }) {
  return (
    <li className="flex items-start gap-2.5">
      <span
        className={cx(
          "mt-0.5 flex size-6 shrink-0 items-center justify-center rounded-full",
          done ? "bg-emerald-100 text-emerald-600" : "bg-slate-100 text-slate-500",
        )}
      >
        {done ? <Check className="size-3.5" /> : <Icon className="size-3.5" />}
      </span>
      <div className="min-w-0">
        <p className={cx("truncate font-medium", done ? "text-slate-500 line-through" : "text-slate-800")}>{title}</p>
        <p className="text-xs text-slate-500">{detail}</p>
      </div>
    </li>
  );
}
