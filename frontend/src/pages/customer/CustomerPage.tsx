import { ShoppingCart } from "lucide-react";
import { useRef, useState } from "react";
import { useNavigate } from "react-router";
import { ActorSwitcher, NeedsActor } from "../../components/Layout";
import { PageHeader } from "../../components/ui";
import { api, newIdempotencyKey } from "../../lib/api";
import { money, shortId } from "../../lib/format";
import { haversineKm } from "../../lib/geo";
import { usePolling } from "../../lib/hooks";
import { useSession } from "../../lib/session";
import { useToast } from "../../lib/toast";
import type { Actor, Restaurant } from "../../lib/types";
import { CartCard } from "./CartCard";
import { EMPTY_CART, cartLines, cartTotal, itemCount, withQuantity, type Cart } from "./cart";
import { MenuCard } from "./MenuCard";
import { OrderHistory } from "./OrderHistory";
import { RestaurantPicker } from "./RestaurantPicker";

export function CustomerPage() {
  return (
    <div>
      <PageHeader
        eyebrow="Customer"
        title="Order food"
        description="Browse restaurants near you, build a cart and check out. The order is tracked live as soon as it is placed."
        actions={<ActorSwitcher role="customer" label="Ordering as" />}
      />
      <NeedsActor role="customer">
        <CustomerWorkspace />
      </NeedsActor>
    </div>
  );
}

function CustomerWorkspace() {
  const { current } = useSession();
  const customer = current("customer");
  if (!customer) return null;
  // Keyed by customer: switching customer starts with a fresh cart and checkout state.
  return <CustomerOrdering key={customer.id} customer={customer} />;
}

/**
 * Restaurants with their menus, nearest to the customer first.
 * Demo mode loads the demo city's restaurants by id rather than "everything nearby": a shared server
 * (e.g. during evaluation) holds many other test restaurants at the same coordinates. A signed-in
 * customer without a demo city gets the real nearby list (GET /api/restaurants?lat&lng).
 */
async function loadRestaurants(customer: Actor, restaurantIds: string[]): Promise<Restaurant[]> {
  if (restaurantIds.length === 0) return (await api.restaurants(customer.token, customer, NEARBY_RADIUS_KM)).restaurants;
  const results = await Promise.allSettled(restaurantIds.map((id) => api.restaurant(customer.token, id)));
  const loaded = results.flatMap((r) => (r.status === "fulfilled" ? [r.value] : []));
  const firstFailure = results.find((r) => r.status === "rejected");
  if (loaded.length === 0 && firstFailure) throw firstFailure.reason;
  return loaded.map((r) => ({ ...r, distance_km: haversineKm(customer, r) })).sort((a, b) => (a.distance_km ?? 0) - (b.distance_km ?? 0));
}

const NEARBY_RADIUS_KM = 10;

function CustomerOrdering({ customer }: { customer: Actor }) {
  const { city, actorById, rememberOrder } = useSession();
  const toast = useToast();
  const navigate = useNavigate();

  const restaurantIds = (city?.restaurants ?? []).map((r) => r.id);
  const nearby = usePolling(() => loadRestaurants(customer, restaurantIds), 60_000, `${customer.id}:${restaurantIds.join(",")}`);
  const restaurants = nearby.data ?? [];
  const nameOf = (r: Restaurant) => actorById(r.id)?.name ?? r.name;

  const [selectedId, setSelectedId] = useState<string | null>(null);
  const selected = restaurants.find((r) => r.id === selectedId) ?? restaurants[0] ?? null;

  const [cart, setCart] = useState<Cart>(EMPTY_CART);
  const cartRestaurant = restaurants.find((r) => r.id === cart.restaurantId) ?? null;
  const lines = cartRestaurant ? cartLines(cart, cartRestaurant.menu) : [];
  const total = cartTotal(lines);

  // One Idempotency-Key per checkout attempt: a retry after a failure reuses it, so the server
  // returns the original order instead of creating a second one. A changed cart is a new request.
  const idempotencyKey = useRef<string | null>(null);
  const cartRef = useRef<HTMLDivElement>(null);
  const [retryKey, setRetryKey] = useState<string | null>(null);
  const [placing, setPlacing] = useState(false);
  const [error, setError] = useState<unknown>(null);

  const changeQuantity = (restaurant: Restaurant, itemId: string, quantity: number) => {
    if (cart.restaurantId && cart.restaurantId !== restaurant.id) {
      toast.push({ tone: "info", title: "Started a new cart", description: `Your cart now holds dishes from ${nameOf(restaurant)}.` });
    }
    setCart((c) => withQuantity(c, restaurant.id, itemId, quantity));
    idempotencyKey.current = null;
    setRetryKey(null);
    setError(null);
  };

  const placeOrder = async () => {
    if (!cartRestaurant || lines.length === 0) return;
    idempotencyKey.current ??= newIdempotencyKey();
    const key = idempotencyKey.current;
    setPlacing(true);
    setError(null);
    try {
      const order = await api.createOrder(
        customer.token,
        {
          restaurant_id: cartRestaurant.id,
          items: lines.map((l) => ({ item_id: l.item.id, name: l.item.name, quantity: l.quantity })),
          delivery_location: { lat: customer.lat, lng: customer.lng },
        },
        key,
      );
      idempotencyKey.current = null;
      rememberOrder(order.id, customer.id);
      setRetryKey(null);
      setCart(EMPTY_CART);
      toast.push({ tone: "success", title: "Order placed", description: `#${shortId(order.id)} · ${money(order.total)}` });
      navigate(`/orders/${order.id}`);
    } catch (err) {
      setError(err);
      setRetryKey(key);
    } finally {
      setPlacing(false);
    }
  };

  return (
    <div className={lines.length ? "space-y-6 pb-20 lg:pb-0" : "space-y-6"}>
      <div className="grid gap-6 lg:grid-cols-3">
        <div className="space-y-6 lg:col-span-2">
          <RestaurantPicker
            restaurants={restaurants}
            loading={nearby.loading}
            error={nearby.error}
            selectedId={selected?.id ?? null}
            subtitle={`In ${city?.name ?? "your area"}, nearest to ${customer.name}'s home first`}
            nameOf={nameOf}
            onSelect={setSelectedId}
          />
          {selected && (
            <MenuCard
              restaurant={selected}
              name={nameOf(selected)}
              quantityOf={(itemId) => (cart.restaurantId === selected.id ? (cart.quantities[itemId] ?? 0) : 0)}
              onChange={(itemId, quantity) => changeQuantity(selected, itemId, quantity)}
            />
          )}
        </div>
        <div ref={cartRef} className="scroll-mt-20 lg:sticky lg:top-6 lg:self-start">
          <CartCard
            restaurantName={cartRestaurant ? nameOf(cartRestaurant) : null}
            lines={lines}
            total={total}
            customerName={customer.name}
            placing={placing}
            error={error}
            retryKey={retryKey}
            onPlaceOrder={placeOrder}
          />
        </div>
      </div>
      <OrderHistory customer={customer} />

      {lines.length > 0 && (
        // Small screens: the cart sits below the menu, so keep the total one tap away.
        <div className="fixed inset-x-0 bottom-0 z-[1000] border-t border-slate-200 bg-white/95 p-3 backdrop-blur lg:hidden">
          <button
            type="button"
            onClick={() => cartRef.current?.scrollIntoView({ behavior: "smooth", block: "start" })}
            className="flex h-12 w-full items-center justify-between rounded-lg bg-brand-600 px-4 text-sm font-medium text-white shadow-sm"
          >
            <span className="flex items-center gap-2">
              <ShoppingCart className="size-4" />
              {itemCount(cart)} {itemCount(cart) === 1 ? "item" : "items"} · {money(total)}
            </span>
            <span>View cart</span>
          </button>
        </div>
      )}
    </div>
  );
}
