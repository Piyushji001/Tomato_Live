// Demo session model: the "city" (riders, restaurants, customers with their JWTs) and the admin login.
// The provider component lives in SessionProvider.tsx; this module holds the types, presets and hook.
import { createContext, useContext } from "react";
import type { RegisterBody } from "./api";
import type { Actor, LatLng, Role } from "./types";

export interface CityPreset {
  key: string;
  name: string;
  center: LatLng;
}

export const CITY_PRESETS: CityPreset[] = [
  { key: "blr", name: "Koramangala, Bengaluru", center: { lat: 12.9352, lng: 77.6245 } },
  { key: "bom", name: "Bandra West, Mumbai", center: { lat: 19.0596, lng: 72.8295 } },
  { key: "del", name: "Connaught Place, Delhi", center: { lat: 28.6315, lng: 77.2167 } },
  { key: "hyd", name: "HITEC City, Hyderabad", center: { lat: 17.4435, lng: 78.3772 } },
];

export const RESTAURANT_NAMES = [
  "Spice Route Kitchen",
  "Napoli Wood-Fired",
  "Dosa Republic",
  "The Biryani House",
  "Green Bowl Co.",
  "Burger Lab",
  "Wok Express",
  "Chai & Chaat",
  "Tandoor Tales",
  "Sushi Point",
];
export const CUSTOMER_NAMES = [
  "Asha Rao",
  "Rahul Mehta",
  "Meera Iyer",
  "Kabir Singh",
  "Ishita Das",
  "Arjun Nair",
  "Zoya Khan",
  "Dev Patel",
];
export const RIDER_NAMES = [
  "Ravi Kumar",
  "Sunil Yadav",
  "Imran Shaikh",
  "Priya Nair",
  "Arif Khan",
  "Deepak Rao",
  "Manoj Pillai",
  "Kiran Joshi",
  "Salim Ansari",
  "Vikram Gowda",
  "Anil Verma",
  "Farhan Ali",
];

export interface DemoCity {
  name: string;
  center: LatLng;
  createdAt: string;
  riders: Actor[];
  restaurants: Actor[];
  customers: Actor[];
}

export interface AdminSession {
  token: string;
  email: string;
}

export type SelectableRole = "customer" | "restaurant" | "rider";

export interface SessionState {
  /** Demo mode: actors created through /api/eval/actors (needs EVAL_ENABLED on the server). */
  city: DemoCity | null;
  /** Real accounts signed in through /api/auth/login or /api/auth/register (work with EVAL disabled). */
  accounts: Actor[];
  admin: AdminSession | null;
  selected: Partial<Record<SelectableRole, string>>;
  /** order id -> customer id, recorded at checkout so the tracking page knows whose token to use. */
  orderOwners: Record<string, string>;
}

export interface SessionContextValue extends SessionState {
  createCity: (opts: { preset: CityPreset; riders: number; restaurants: number; customers: number; capacity: number }) => Promise<DemoCity>;
  resetCity: () => void;
  loginAdmin: (email: string, password: string) => Promise<void>;
  logoutAdmin: () => void;
  /** Sign in with any account (admins get the ops session). Returns its role. */
  signIn: (email: string, password: string) => Promise<Role>;
  register: (body: RegisterBody) => Promise<void>;
  removeAccount: (actorId: string) => void;
  rememberOrder: (orderId: string, customerId: string) => void;
  /** Every actor available for a role: the demo city's plus signed-in accounts. */
  actorsFor: (role: SelectableRole) => Actor[];
  select: (role: SelectableRole, id: string) => void;
  /** The actor currently selected for a role (falls back to the first one). */
  current: (role: SelectableRole) => Actor | null;
  actorById: (id: string | null | undefined) => Actor | null;
}

export const SessionContext = createContext<SessionContextValue | null>(null);

export function useSession(): SessionContextValue {
  const ctx = useContext(SessionContext);
  if (!ctx) throw new Error("useSession must be used inside <SessionProvider>");
  return ctx;
}
