// Browser-side simulation of the field: riders that drive, restaurants that cook, customers that order.
// Everything goes through the real public API, exactly like real apps would, so the demo exercises the
// real dispatch, state machine, payments and tracking.
import { ApiError, api, errorMessage, newIdempotencyKey } from "./api";
import { bearing, haversineKm, moveTowards } from "./geo";
import type { Actor, LatLng, MenuItem, Order } from "./types";

/**
 * Who is driving each actor right now (city autopilot, rider page, restaurant page).
 * Two bots driving the same rider would send conflicting pings and race each other's accepts,
 * so every bot claims its actor first and screens show why their own switch is disabled.
 */
class DriverRegistry {
  private owners = new Map<string, string>();
  private listeners = new Set<() => void>();

  /** Returns false if someone else already drives this actor. */
  claim(actorId: string, owner: string): boolean {
    const current = this.owners.get(actorId);
    if (current && current !== owner) return false;
    this.owners.set(actorId, owner);
    this.notify();
    return true;
  }

  release(actorId: string, owner: string): void {
    if (this.owners.get(actorId) !== owner) return;
    this.owners.delete(actorId);
    this.notify();
  }

  ownerOf = (actorId: string): string | null => this.owners.get(actorId) ?? null;

  subscribe = (listener: () => void): (() => void) => {
    this.listeners.add(listener);
    return () => this.listeners.delete(listener);
  };

  private notify(): void {
    this.listeners.forEach((l) => l());
  }
}

export const drivers = new DriverRegistry();
const CITY_AUTOPILOT = "the city autopilot (Ops dashboard)";

export type RiderPhase = "idle" | "to_pickup" | "to_dropoff";

export interface RiderBotState {
  riderId: string;
  name: string;
  position: LatLng;
  phase: RiderPhase;
  /** The order the rider is working on right now (next pickup or next drop-off). */
  orderId: string | null;
  /** A second order on the same route (batching), if the dispatcher gave the rider one. */
  batchedOrderId: string | null;
  target: LatLng | null;
  delivered: number;
  lastAction: string;
  lastError: string | null;
}

export interface RiderBotOptions {
  speedKmph: number; // simulated driving speed (fast in demos so a delivery takes ~1 minute)
  pingEveryMs: number; // location ping interval (real apps: 5000)
  offerPollMs: number; // how often to check for offers
  acceptRate: number; // 0..1 chance to accept an offer when idle (the rest are declined -> next rider)
}

export const DEFAULT_RIDER_OPTIONS: RiderBotOptions = { speedKmph: 60, pingEveryMs: 2000, offerPollMs: 1500, acceptRate: 1 };

interface Job {
  id: string;
  pickup: LatLng;
  dropoff: LatLng;
}

/**
 * Drives one rider: go online, accept offers, ride to the restaurant, pick up, ride to the customer, deliver.
 * Like a real rider it can carry up to `capacity` orders: it collects every pickup first (nearest first),
 * then delivers (nearest first). Offers the dispatcher batched onto the current route
 * (`batched_with`) are labelled as such. Offers beyond capacity are declined at once so they move on.
 */
export class RiderBot {
  state: RiderBotState;
  private timer: number | undefined;
  private busy = false;
  private lastTick = 0;
  private lastPing = 0;
  private lastOfferPoll = 0;
  private toPickUp: Job[] = [];
  private toDeliver: Job[] = [];

  constructor(
    private rider: Actor,
    private opts: RiderBotOptions,
    private onChange: (s: RiderBotState) => void,
    start?: LatLng,
  ) {
    this.state = {
      riderId: rider.id,
      name: rider.name,
      position: start ?? { lat: rider.lat, lng: rider.lng },
      phase: "idle",
      orderId: null,
      batchedOrderId: null,
      target: null,
      delivered: 0,
      lastAction: "Starting",
      lastError: null,
    };
  }

  get running(): boolean {
    return this.timer !== undefined;
  }

  setOptions(opts: Partial<RiderBotOptions>) {
    this.opts = { ...this.opts, ...opts };
  }

  /** Take over a delivery the rider already accepted (e.g. by hand): ride to the restaurant or straight to the customer. */
  resumeOrder(order: Pick<Order, "id" | "status" | "pickup" | "dropoff">) {
    const job = { id: order.id, pickup: order.pickup, dropoff: order.dropoff };
    if (order.status === "READY") this.toPickUp.push(job);
    else if (order.status === "PICKED_UP") this.toDeliver.push(job);
    this.refreshRoute(order.status === "READY" ? "Resuming: heading to restaurant" : "Resuming: heading to customer");
  }

  start() {
    if (this.timer !== undefined) return;
    this.lastTick = performance.now();
    this.timer = window.setInterval(() => void this.tick(), 500);
    void this.tick();
  }

  stop() {
    window.clearInterval(this.timer);
    this.timer = undefined;
    this.update({ lastAction: "Paused" });
  }

  private update(patch: Partial<RiderBotState>) {
    this.state = { ...this.state, ...patch };
    this.onChange(this.state);
  }

  /** Derive phase/target from the job queues: collect every pickup first, then deliver; nearest stop first. */
  private refreshRoute(lastAction?: string) {
    const here = this.state.position;
    const nearest = (jobs: Job[], stop: "pickup" | "dropoff") =>
      jobs.reduce<Job | undefined>(
        (best, j) => (!best || haversineKm(here, j[stop]) < haversineKm(here, best[stop]) ? j : best),
        undefined,
      );
    const pickup = nearest(this.toPickUp, "pickup");
    const drop = pickup ? undefined : nearest(this.toDeliver, "dropoff");
    const all = [...this.toPickUp, ...this.toDeliver];
    const current = pickup ?? drop ?? null;
    this.update({
      phase: pickup ? "to_pickup" : drop ? "to_dropoff" : "idle",
      orderId: current?.id ?? null,
      batchedOrderId: all.find((j) => j.id !== current?.id)?.id ?? null,
      target: pickup ? pickup.pickup : drop ? drop.dropoff : null,
      ...(lastAction ? { lastAction } : {}),
    });
  }

  private dropJob(orderId: string) {
    this.toPickUp = this.toPickUp.filter((j) => j.id !== orderId);
    this.toDeliver = this.toDeliver.filter((j) => j.id !== orderId);
  }

  private async tick() {
    if (this.busy) return;
    this.busy = true;
    const now = performance.now();
    const dtHours = (now - this.lastTick) / 3_600_000;
    this.lastTick = now;
    try {
      // 1. Drive toward the current target.
      let arrived = false;
      if (this.state.target) {
        const step = moveTowards(this.state.position, this.state.target, this.opts.speedKmph * dtHours);
        arrived = step.arrived;
        this.update({ position: step.position });
      }

      // 2. Report location (this is what customers see moving on their map).
      if (now - this.lastPing >= this.opts.pingEveryMs) {
        this.lastPing = now;
        const heading = this.state.target ? bearing(this.state.position, this.state.target) : undefined;
        await api.ping(this.rider.token, this.rider.id, {
          ...this.state.position,
          speed_kmph: this.state.target ? this.opts.speedKmph : 0,
          ...(heading === undefined ? {} : { heading }),
        });
      }

      // 3. Offers.
      if (now - this.lastOfferPoll >= this.opts.offerPollMs) {
        this.lastOfferPoll = now;
        await this.handleOffers();
      }

      // 4. Arrived somewhere: move the order(s) forward.
      if (arrived) await this.handleArrival();
    } catch (err) {
      this.update({ lastError: errorMessage(err) });
    } finally {
      this.busy = false;
    }
  }

  private async handleOffers() {
    const { offers } = await api.offers(this.rider.token, this.rider.id);
    const capacity = this.rider.capacity ?? 2;
    for (const offer of offers) {
      const job = { id: offer.order_id, pickup: offer.pickup, dropoff: offer.dropoff };
      const load = this.toPickUp.length + this.toDeliver.length;
      const order = `#${shortOrder(offer.order_id)}`;
      try {
        if (load < capacity && Math.random() <= this.opts.acceptRate) {
          await api.acceptOffer(this.rider.token, this.rider.id, offer.offer_id);
          this.toPickUp.push(job);
          const how = offer.batched_with
            ? `batched ${order} on the same route`
            : load > 0
              ? `took a 2nd order ${order}`
              : `accepted ${order}`;
          this.refreshRoute(`${how[0].toUpperCase()}${how.slice(1)}, heading to restaurant`);
          this.update({ lastError: null });
        } else {
          // Full (or choosing not to): hand it straight back so the dispatcher offers it to the next rider now.
          await api.rejectOffer(this.rider.token, this.rider.id, offer.offer_id);
          this.update({ lastAction: `Declined ${order}` });
        }
      } catch (err) {
        // The offer may have just expired or been cancelled: that is normal, keep going.
        if (!(err instanceof ApiError && err.status === 409)) throw err;
      }
    }
  }

  private async handleArrival() {
    const here = this.state.position;
    if (this.state.phase === "to_pickup") {
      // Pick up every order waiting at this restaurant (batched orders share the pickup point).
      const atThisStop = this.toPickUp.filter((j) => haversineKm(here, j.pickup) < 0.05);
      const picked: Job[] = [];
      for (const job of atThisStop) {
        try {
          await api.setStatus(this.rider.token, job.id, "PICKED_UP");
          picked.push(job);
        } catch (err) {
          if (!(err instanceof ApiError && err.status === 409)) throw err; // e.g. cancelled by ops: skip it
        }
      }
      this.toPickUp = this.toPickUp.filter((j) => !atThisStop.includes(j));
      this.toDeliver.push(...picked);
      const ids = picked.map((j) => `#${shortOrder(j.id)}`).join(" + ");
      this.refreshRoute(picked.length ? `Picked up ${ids}` : "Order no longer available");
    } else if (this.state.phase === "to_dropoff" && this.state.orderId) {
      const orderId = this.state.orderId;
      try {
        await api.setStatus(this.rider.token, orderId, "DELIVERED");
        this.update({ delivered: this.state.delivered + 1 });
      } catch (err) {
        if (!(err instanceof ApiError && err.status === 409)) throw err;
      }
      this.dropJob(orderId);
      this.refreshRoute(`Delivered #${shortOrder(orderId)}`);
    }
  }
}

const shortOrder = (id: string) => id.slice(0, 8);

/** Restaurant autopilot: accept paid orders, mark them READY after a short prep time. */
export class RestaurantBot {
  private timer: number | undefined;
  private busy = false;
  constructor(
    private restaurant: Actor,
    private prepSeconds: number,
    private onAction?: (msg: string) => void,
  ) {}

  start() {
    if (this.timer !== undefined) return;
    this.timer = window.setInterval(() => void this.tick(), 2000);
  }

  stop() {
    window.clearInterval(this.timer);
    this.timer = undefined;
  }

  private async tick() {
    if (this.busy) return; // a slow tick must not overlap the next one (double accepts)
    this.busy = true;
    try {
      const { orders } = await api.listOrders(this.restaurant.token, { limit: 100 });
      for (const o of orders) {
        try {
          await this.advance(o);
        } catch {
          // One order failing (e.g. cancelled a moment ago) must not stall the others; next tick retries.
        }
      }
    } catch {
      // Listing failed (network blip): the next tick retries.
    } finally {
      this.busy = false;
    }
  }

  private async advance(o: Order) {
    if (o.status === "PLACED" && o.payment_status === "PAID") {
      await api.setStatus(this.restaurant.token, o.id, "ACCEPTED");
      this.onAction?.(`${this.restaurant.name} accepted ${o.id.slice(0, 8)}`);
    } else if (o.status === "ACCEPTED" && o.timestamps.accepted_at) {
      const age = (Date.now() - new Date(o.timestamps.accepted_at).getTime()) / 1000;
      if (age >= this.prepSeconds) {
        await api.setStatus(this.restaurant.token, o.id, "READY");
        this.onAction?.(`${this.restaurant.name} marked ${o.id.slice(0, 8)} ready`);
      }
    }
  }
}

/** Unbiased random sample of `count` items (Fisher-Yates on a copy). */
export function sample<T>(items: readonly T[], count: number, random: () => number = Math.random): T[] {
  const copy = [...items];
  for (let i = copy.length - 1; i > 0; i--) {
    const j = Math.floor(random() * (i + 1));
    [copy[i], copy[j]] = [copy[j], copy[i]];
  }
  return copy.slice(0, count);
}

/** Place one order (random items) for a customer at a restaurant, then pay through the mock provider. */
async function placeRandomOrder(customer: Actor, restaurant: Actor, menus: Map<string, MenuItem[]>): Promise<Order> {
  let menu = menus.get(restaurant.id);
  if (!menu) {
    menu = (await api.restaurant(customer.token, restaurant.id)).menu;
    menus.set(restaurant.id, menu);
  }
  const count = 1 + Math.floor(Math.random() * Math.min(3, menu.length));
  const items = sample(menu, count).map((m) => ({ item_id: m.id, name: m.name, quantity: 1 + Math.floor(Math.random() * 2) }));
  const order = await api.createOrder(
    customer.token,
    { restaurant_id: restaurant.id, items, delivery_location: { lat: customer.lat, lng: customer.lng } },
    newIdempotencyKey(),
  );
  await api.mockPay(customer.token, order.id);
  return order;
}

export interface FleetSnapshot {
  running: boolean;
  riders: RiderBotState[];
  ordersPlaced: number;
  log: { at: number; message: string }[];
}

/** The whole city on autopilot: every rider drives, every restaurant cooks, customers keep ordering. */
export class FleetSimulator {
  private riderBots: RiderBot[] = [];
  private restaurantBots: RestaurantBot[] = [];
  private orderTimer: number | undefined;
  private menus = new Map<string, MenuItem[]>();
  private claimed: string[] = [];
  private snapshot: FleetSnapshot = { running: false, riders: [], ordersPlaced: 0, log: [] };
  private listeners = new Set<(s: FleetSnapshot) => void>();

  constructor(
    private city: { riders: Actor[]; restaurants: Actor[]; customers: Actor[] },
    private opts: { speedKmph: number; prepSeconds: number; orderEveryMs: number },
  ) {}

  subscribe(fn: (s: FleetSnapshot) => void): () => void {
    this.listeners.add(fn);
    fn(this.snapshot);
    return () => this.listeners.delete(fn);
  }

  private emit(patch: Partial<FleetSnapshot>) {
    this.snapshot = { ...this.snapshot, ...patch };
    this.listeners.forEach((l) => l(this.snapshot));
  }

  private log(message: string) {
    this.emit({ log: [{ at: Date.now(), message }, ...this.snapshot.log].slice(0, 60) });
  }

  start() {
    if (this.snapshot.running) return;
    // Actors already driven by hand on their own screen are left alone (see DriverRegistry).
    const mine = (a: Actor) => {
      const ok = drivers.claim(a.id, CITY_AUTOPILOT);
      if (ok) this.claimed.push(a.id);
      else this.log(`${a.name} is on autopilot from their own screen; skipped`);
      return ok;
    };
    const riders = this.city.riders.filter(mine);
    const restaurants = this.city.restaurants.filter(mine);
    const riderOpts = { ...DEFAULT_RIDER_OPTIONS, speedKmph: this.opts.speedKmph };
    this.riderBots = riders.map(
      (r) =>
        new RiderBot(r, riderOpts, () => {
          this.emit({ riders: this.riderBots.map((b) => b.state) });
        }),
    );
    this.restaurantBots = restaurants.map((r) => new RestaurantBot(r, this.opts.prepSeconds, (m) => this.log(m)));
    // Riders may still hold deliveries from an earlier run (Stop, page reload): finish those before taking new offers.
    this.riderBots.forEach((bot, i) => void this.resumeThenStart(bot, riders[i]));
    this.restaurantBots.forEach((b) => b.start());
    this.orderTimer = window.setInterval(() => void this.placeOne(), this.opts.orderEveryMs);
    this.emit({ running: true, riders: this.riderBots.map((b) => b.state) });
    this.log("Autopilot started");
    void this.placeOne();
  }

  stop() {
    this.riderBots.forEach((b) => b.stop());
    this.restaurantBots.forEach((b) => b.stop());
    window.clearInterval(this.orderTimer);
    this.orderTimer = undefined;
    this.claimed.forEach((id) => drivers.release(id, CITY_AUTOPILOT));
    this.claimed = [];
    this.emit({ running: false });
    this.log("Autopilot stopped");
  }

  private async resumeThenStart(bot: RiderBot, rider: Actor) {
    try {
      const { active_orders } = await api.rider(rider.token, rider.id);
      // A rider can hold up to `capacity` orders: resume every one of them.
      for (const active of active_orders) bot.resumeOrder(await api.getOrder(rider.token, active.id));
    } catch {
      // Could not check: the rider simply starts idle.
    }
    if (this.snapshot.running) bot.start();
  }

  private async placeOne() {
    const { customers, restaurants } = this.city;
    if (!customers.length || !restaurants.length) return;
    const customer = customers[Math.floor(Math.random() * customers.length)];
    const restaurant = restaurants[Math.floor(Math.random() * restaurants.length)];
    try {
      const order = await placeRandomOrder(customer, restaurant, this.menus);
      this.emit({ ordersPlaced: this.snapshot.ordersPlaced + 1 });
      this.log(`${customer.name} ordered from ${restaurant.name} (${order.id.slice(0, 8)})`);
    } catch (err) {
      this.log(`Order failed: ${errorMessage(err)}`);
    }
  }
}
