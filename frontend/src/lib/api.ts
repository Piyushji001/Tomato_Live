// Thin typed client for the Tomato Live API. Same origin in dev (Vite proxy) and prod (FastAPI serves the build).
import type {
  AuthResponse,
  DispatchOffer,
  Invariants,
  LatLng,
  Offer,
  OnlineRider,
  OpsConfig,
  OpsDelayRow,
  OpsStats,
  Order,
  OrderDispatch,
  OrderStatus,
  Restaurant,
  RiderStatus,
  Role,
  SupportAnswer,
  Surge,
} from "./types";

/** Every API error has the same envelope: {"error": {code, message, details, request_id}}. */
export class ApiError extends Error {
  constructor(
    public status: number,
    public code: string,
    message: string,
    public details?: unknown,
    public requestId?: string,
  ) {
    super(message);
  }
}

interface RequestOptions {
  method?: string;
  token?: string;
  body?: unknown;
  headers?: Record<string, string>;
  signal?: AbortSignal;
}

export async function request<T>(path: string, opts: RequestOptions = {}): Promise<T> {
  const headers: Record<string, string> = { Accept: "application/json", ...(opts.headers ?? {}) };
  if (opts.body !== undefined) headers["Content-Type"] = "application/json";
  if (opts.token) headers.Authorization = `Bearer ${opts.token}`;
  let resp: Response;
  try {
    resp = await fetch(path, {
      method: opts.method ?? "GET",
      headers,
      body: opts.body === undefined ? undefined : JSON.stringify(opts.body),
      signal: opts.signal,
    });
  } catch (err) {
    if ((err as Error).name === "AbortError") throw err;
    throw new ApiError(0, "NETWORK_ERROR", "Cannot reach the server");
  }
  const text = await resp.text();
  const data = text ? safeJson(text) : null;
  if (!resp.ok) {
    const e = (data as { error?: { code?: string; message?: string; details?: unknown; request_id?: string } } | null)?.error;
    throw new ApiError(resp.status, e?.code ?? `HTTP_${resp.status}`, e?.message ?? resp.statusText, e?.details, e?.request_id);
  }
  return data as T;
}

function safeJson(text: string): unknown {
  try {
    return JSON.parse(text);
  } catch {
    return text;
  }
}

/** `crypto.randomUUID` only exists on HTTPS/localhost; `getRandomValues` also works on plain http://<server-ip>. */
export function newIdempotencyKey(): string {
  if (typeof crypto.randomUUID === "function") return crypto.randomUUID();
  return Array.from(crypto.getRandomValues(new Uint8Array(16)), (b) => b.toString(16).padStart(2, "0")).join("");
}

export interface RegisterBody extends LatLng {
  role: Exclude<Role, "admin">;
  name: string;
  email: string;
  password: string;
  capacity?: number;
}

export interface CreateOrderBody {
  restaurant_id: string;
  items: { item_id?: string; name: string; quantity: number; price?: number }[];
  delivery_location?: LatLng;
  notes?: string;
}

export const api = {
  health: () => request<{ status: string; checks: Record<string, string> }>("/health"),

  createActors: (body: {
    riders: number;
    restaurants: number;
    customers: number;
    near: LatLng;
    rider_capacity: number;
    spread_km?: number;
  }) =>
    request<{
      riders: { id: string; token: string; capacity: number; lat: number; lng: number }[];
      restaurants: { id: string; token: string; lat: number; lng: number }[];
      customers: { id: string; token: string; lat: number; lng: number }[];
    }>("/api/eval/actors", { method: "POST", body }),

  login: (email: string, password: string) => request<AuthResponse>("/api/auth/login", { method: "POST", body: { email, password } }),
  register: (body: RegisterBody) => request<AuthResponse>("/api/auth/register", { method: "POST", body }),

  restaurants: (token: string, near?: LatLng, radiusKm = 10) =>
    request<{ restaurants: Restaurant[] }>(
      near ? `/api/restaurants?lat=${near.lat}&lng=${near.lng}&radius_km=${radiusKm}` : "/api/restaurants",
      { token },
    ),
  restaurant: (token: string, id: string) => request<Restaurant>(`/api/restaurants/${id}`, { token }),
  saveMenu: (token: string, id: string, items: { id?: string; name: string; price: number }[]) =>
    request<Restaurant>(`/api/restaurants/${id}/menu`, { method: "PUT", token, body: { items } }),

  createOrder: (token: string, body: CreateOrderBody, idempotencyKey: string) =>
    request<Order>("/api/orders", { method: "POST", token, body, headers: { "Idempotency-Key": idempotencyKey } }),
  listOrders: (token: string, params: { status?: OrderStatus; limit?: number } = {}) => {
    const q = new URLSearchParams();
    if (params.status) q.set("status", params.status);
    q.set("limit", String(params.limit ?? 50));
    return request<{ orders: Order[] }>(`/api/orders?${q}`, { token });
  },
  getOrder: (token: string, id: string) => request<Order>(`/api/orders/${id}`, { token }),
  setStatus: (token: string, id: string, status: OrderStatus, reason?: string) =>
    request<Order>(`/api/orders/${id}/status`, { method: "POST", token, body: reason ? { status, reason } : { status } }),
  mockPay: (token: string, orderId: string) =>
    request<{ outcome: string; payment_status: string }>("/api/payments/mock/checkout", {
      method: "POST",
      token,
      body: { order_id: orderId },
    }),

  ping: (token: string, riderId: string, body: LatLng & { speed_kmph?: number; heading?: number }) =>
    request<{ accepted: boolean; online: boolean; active_orders: string[] }>(`/api/riders/${riderId}/location`, {
      method: "POST",
      token,
      body,
    }),
  offers: (token: string, riderId: string) => request<{ offers: Offer[] }>(`/api/riders/${riderId}/offers`, { token }),
  acceptOffer: (token: string, riderId: string, offerId: string) =>
    request<{ offer_id: string; order_id: string; status: string; order: Order }>(`/api/riders/${riderId}/offers/${offerId}/accept`, {
      method: "POST",
      token,
    }),
  rejectOffer: (token: string, riderId: string, offerId: string) =>
    request<{ offer_id: string; status: string }>(`/api/riders/${riderId}/offers/${offerId}/reject`, {
      method: "POST",
      token,
    }),
  rider: (token: string, riderId: string) => request<RiderStatus>(`/api/riders/${riderId}`, { token }),

  ask: (token: string, orderId: string, question: string) =>
    request<SupportAnswer>("/api/support/ask", { method: "POST", token, body: { order_id: orderId, question } }),

  ops: {
    stats: (token: string) => request<OpsStats>("/api/ops/stats", { token }),
    delays: (token: string, onlyLate = true) =>
      request<{ summary: Record<string, number>; count: number; orders: OpsDelayRow[] }>(
        `/api/ops/delays?only_late=${onlyLate}&limit=100`,
        { token },
      ),
    invariants: (token: string) => request<Invariants>("/api/ops/invariants", { token }),
    surge: (token: string, at: LatLng, radiusKm = 5) =>
      request<Surge>(`/api/ops/surge?lat=${at.lat}&lng=${at.lng}&radius_km=${radiusKm}`, { token }),
    ridersOnline: (token: string) => request<{ count: number; riders: OnlineRider[] }>("/api/ops/riders/online", { token }),
    dispatches: (token: string, limit = 25) => request<{ offers: DispatchOffer[] }>(`/api/ops/dispatches?limit=${limit}`, { token }),
    orderDispatch: (token: string, orderId: string) => request<OrderDispatch>(`/api/ops/orders/${orderId}/dispatch`, { token }),
    config: (token: string) => request<OpsConfig>("/api/ops/config", { token }),
    reset: (token: string) =>
      request<{ ok: boolean; deleted: { orders: number; offers: number; eval_actors: number } }>("/api/ops/reset", {
        method: "POST",
        token,
      }),
  },
};

export function errorMessage(err: unknown): string {
  if (err instanceof ApiError) return `${err.message} (${err.code})`;
  if (err instanceof Error) return err.message;
  return String(err);
}
