// Persists the demo session in localStorage so every screen (and every browser tab) shares the same actors.
import { useCallback, useEffect, useMemo, useState, type ReactNode } from "react";
import { api } from "./api";
import type { Actor, AuthResponse } from "./types";
import {
  CITY_PRESETS,
  CUSTOMER_NAMES,
  RESTAURANT_NAMES,
  RIDER_NAMES,
  SessionContext,
  type DemoCity,
  type SelectableRole,
  type SessionContextValue,
  type SessionState,
} from "./session";

const STORAGE_KEY = "tomato-live.session.v1";
const EMPTY: SessionState = { city: null, accounts: [], admin: null, selected: {}, orderOwners: {} };
const MAX_REMEMBERED_ORDERS = 200;

const nameFor = (names: string[], i: number, prefix: string) => names[i] ?? `${prefix} ${i + 1}`;

/** Accounts created straight through the API may have no location yet: place them in the default area. */
function toActor({ token, user }: AuthResponse): Actor {
  if (user.role === "admin") throw new Error("Admin accounts use the ops dashboard");
  const { lat, lng } = CITY_PRESETS[0].center;
  return {
    id: user.id,
    token,
    role: user.role,
    name: user.name,
    lat: user.lat ?? lat,
    lng: user.lng ?? lng,
    capacity: user.capacity ?? undefined,
  };
}

function parse(raw: string | null): SessionState | null {
  if (!raw) return null;
  try {
    return { ...EMPTY, ...(JSON.parse(raw) as Partial<SessionState>) };
  } catch {
    return null; // corrupted or foreign value: ignore it
  }
}

function load(): SessionState {
  return parse(localStorage.getItem(STORAGE_KEY)) ?? EMPTY;
}

export function SessionProvider({ children }: { children: ReactNode }) {
  const [state, setState] = useState<SessionState>(load);

  useEffect(() => {
    localStorage.setItem(STORAGE_KEY, JSON.stringify(state));
  }, [state]);

  // Keep tabs in sync (e.g. the rider app in one tab, customer tracking in another).
  useEffect(() => {
    const onStorage = (e: StorageEvent) => {
      if (e.key !== STORAGE_KEY) return;
      const next = parse(e.newValue);
      if (next) setState(next);
    };
    window.addEventListener("storage", onStorage);
    return () => window.removeEventListener("storage", onStorage);
  }, []);

  const createCity = useCallback<SessionContextValue["createCity"]>(async ({ preset, riders, restaurants, customers, capacity }) => {
    const res = await api.createActors({ riders, restaurants, customers, near: preset.center, rider_capacity: capacity, spread_km: 2 });
    const city: DemoCity = {
      name: preset.name,
      center: preset.center,
      createdAt: new Date().toISOString(),
      riders: res.riders.map((r, i) => ({ ...r, role: "rider", name: nameFor(RIDER_NAMES, i, "Rider") })),
      restaurants: res.restaurants.map((r, i) => ({ ...r, role: "restaurant", name: nameFor(RESTAURANT_NAMES, i, "Restaurant") })),
      customers: res.customers.map((c, i) => ({ ...c, role: "customer", name: nameFor(CUSTOMER_NAMES, i, "Customer") })),
    };
    setState((s) => ({
      ...s,
      city,
      selected: { customer: city.customers[0]?.id, restaurant: city.restaurants[0]?.id, rider: city.riders[0]?.id },
    }));
    return city;
  }, []);

  const resetCity = useCallback(() => setState((s) => ({ ...s, city: null, selected: {}, orderOwners: {} })), []);

  const loginAdmin = useCallback(async (email: string, password: string) => {
    const res = await api.login(email, password);
    if (res.user.role !== "admin") throw new Error("This account is not an admin");
    setState((s) => ({ ...s, admin: { token: res.token, email } }));
  }, []);

  const logoutAdmin = useCallback(() => setState((s) => ({ ...s, admin: null })), []);

  const select = useCallback((role: SelectableRole, id: string) => {
    setState((s) => ({ ...s, selected: { ...s.selected, [role]: id } }));
  }, []);

  const addAccount = useCallback((actor: Actor) => {
    setState((s) => ({
      ...s,
      accounts: [...s.accounts.filter((a) => a.id !== actor.id), actor],
      selected: { ...s.selected, [actor.role]: actor.id },
    }));
  }, []);

  const signIn = useCallback(
    async (email: string, password: string) => {
      const res = await api.login(email, password);
      if (res.user.role === "admin") setState((s) => ({ ...s, admin: { token: res.token, email } }));
      else addAccount(toActor(res));
      return res.user.role;
    },
    [addAccount],
  );

  const register = useCallback<SessionContextValue["register"]>(
    async (body) => {
      addAccount(toActor(await api.register(body)));
    },
    [addAccount],
  );

  const removeAccount = useCallback((actorId: string) => {
    setState((s) => ({ ...s, accounts: s.accounts.filter((a) => a.id !== actorId) }));
  }, []);

  const rememberOrder = useCallback((orderId: string, customerId: string) => {
    setState((s) => {
      const entries = Object.entries({ ...s.orderOwners, [orderId]: customerId });
      return { ...s, orderOwners: Object.fromEntries(entries.slice(-MAX_REMEMBERED_ORDERS)) };
    });
  }, []);

  const value = useMemo<SessionContextValue>(() => {
    const { city, accounts } = state;
    const all = [...(city ? [...city.riders, ...city.restaurants, ...city.customers] : []), ...accounts];
    const listFor = (role: SelectableRole) => [
      ...(!city ? [] : role === "rider" ? city.riders : role === "restaurant" ? city.restaurants : city.customers),
      ...accounts.filter((a) => a.role === role),
    ];
    return {
      ...state,
      createCity,
      resetCity,
      loginAdmin,
      logoutAdmin,
      select,
      signIn,
      register,
      removeAccount,
      rememberOrder,
      actorsFor: listFor,
      current: (role) => {
        const list = listFor(role);
        return list.find((a) => a.id === state.selected[role]) ?? list[0] ?? null;
      },
      actorById: (id) => (id ? (all.find((a) => a.id === id) ?? null) : null),
    };
  }, [state, createCity, resetCity, loginAdmin, logoutAdmin, select, signIn, register, removeAccount, rememberOrder]);

  return <SessionContext.Provider value={value}>{children}</SessionContext.Provider>;
}
