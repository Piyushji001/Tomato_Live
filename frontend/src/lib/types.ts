// Types mirror the backend JSON exactly (see app/orders/serializers.py, app/riders/router.py, app/tracking/publisher.py).

export type Role = "customer" | "restaurant" | "rider" | "admin";
export type OrderStatus = "PLACED" | "ACCEPTED" | "READY" | "PICKED_UP" | "DELIVERED" | "CANCELLED";
export type PaymentStatus = "PENDING" | "PAID" | "FAILED" | "REFUND_REQUIRED";

export interface LatLng {
  lat: number;
  lng: number;
}

/** A demo user with a JWT (created through /api/eval/actors). `name` is a friendly local label. */
export interface Actor extends LatLng {
  id: string;
  token: string;
  role: Exclude<Role, "admin">;
  name: string;
  capacity?: number;
}

/** POST /api/auth/login and /api/auth/register. */
export interface AuthResponse {
  token: string;
  user: { id: string; role: Role; name: string; email: string; lat: number | null; lng: number | null; capacity: number | null };
}

export interface MenuItem {
  id: string;
  name: string;
  price: number;
}

export interface Restaurant extends LatLng {
  id: string;
  name: string;
  menu: MenuItem[];
  distance_km?: number | null;
}

export interface OrderItem {
  name: string;
  item_id?: string | null;
  quantity: number;
  unit_price: number | null;
  line_total: number | null;
}

export interface Eta {
  seconds: number | null;
  minutes: number | null;
  at: string | null;
  stage: string;
  distance_km: number | null;
}

export interface RiderLocation extends LatLng {
  id: string;
  heading: number | null;
  speed_kmph: number | null;
  last_seen_at: string | null;
  online: boolean;
}

export interface Delay {
  code: string;
  label: string;
  is_late: boolean;
  minutes_late: number | null;
  stage: string;
  root_cause?: string | null;
  evidence: string[];
}

export type DispatchState = "NOT_STARTED" | "SEARCHING" | "ASSIGNED" | "CANCELLED";

export interface Order {
  id: string;
  status: OrderStatus;
  total: number;
  subtotal: number;
  delivery_fee: number;
  currency: string;
  payment_status: PaymentStatus;
  customer_id: string;
  restaurant_id: string;
  rider_id: string | null;
  items: OrderItem[];
  pickup: LatLng;
  dropoff: LatLng;
  notes: string | null;
  prep_minutes: number | null;
  promised_at: string | null;
  dispatch: { state: DispatchState; attempts: number; batched_with: string | null };
  cancel_reason: string | null;
  cancelled_by: string | null;
  created_at: string;
  updated_at: string;
  timestamps: Record<string, string | null>;
  version: number;
  tracking: { sse_url: string };
  // Only on GET /api/orders/{id}:
  rider?: RiderLocation | null;
  eta?: Eta | null;
  delay?: Delay | null;
}

export interface Offer {
  offer_id: string;
  order_id: string;
  status: string;
  expires_at: string;
  expires_in_seconds: number;
  distance_km: number | null;
  pickup: LatLng;
  dropoff: LatLng;
  restaurant_id: string;
  total: number;
  batched_with: string | null;
}

export interface RiderStatus {
  id: string;
  capacity: number;
  slots_used: number;
  free_slots: number;
  online: boolean;
  location: RiderLocation | null;
  active_orders: { id: string; status: OrderStatus }[];
  pending_offers: number;
}

/** One message on the SSE tracking stream (events are unnamed; the kind is `type`). */
export interface TrackingEvent {
  type: "snapshot" | "status" | "location";
  order_id: string;
  status: OrderStatus;
  event?: string;
  rider: RiderLocation | null;
  location: LatLng | null;
  eta: Eta;
  ts: string;
}

export interface SupportAnswer {
  order_id: string;
  question: string;
  intent: "where_is_my_order" | "why_is_it_late" | "order_status" | "other";
  answer: string;
  facts: Record<string, unknown>;
  delay: Delay;
  tool_calls: { name: string; arguments: Record<string, unknown>; by: "server" | "llm" }[];
  provider: "anthropic" | "openai" | "rules";
  model: string | null;
  grounded: boolean;
  guardrail: "passed" | "replaced_llm_answer" | "rules_only";
}

export interface OpsStats {
  orders_by_status: Record<string, number>;
  orders_by_payment_status: Record<string, number>;
  offers_by_status: Record<string, number>;
  avg_seconds: { ready_to_assigned: number | null; assigned_to_delivered: number | null; placed_to_delivered: number | null };
  riders_online: number;
  [key: string]: unknown;
}

export interface OpsDelayRow {
  order_id: string;
  status: OrderStatus;
  restaurant_id: string;
  rider_id: string | null;
  promised_at: string | null;
  delay: Delay;
}

export interface Invariants {
  ok: boolean;
  totals: Record<string, number>;
  violations: Record<string, unknown[]>;
}

export interface Surge {
  waiting_orders: number;
  available_riders: number;
  factor: number;
  level: "normal" | "high";
  radius_km: number;
}

export interface OnlineRider {
  id: string;
  /** null for a moment when a rider goes offline between the two Redis reads. */
  lat: number | null;
  lng: number | null;
  last_seen_at: string | null;
}

export type OfferStatus = "PENDING" | "ACCEPTED" | "REJECTED" | "EXPIRED" | "CANCELLED";

/** One rider in the ranking the dispatcher saw when it made an offer (nearest first, batching bonus applied). */
export interface DispatchCandidate {
  rider_id: string;
  distance_km: number | null;
  score: number | null;
  batched_with: string | null;
}

/** One dispatch offer as recorded by the dispatcher (GET /api/ops/dispatches, /api/ops/orders/{id}/dispatch). */
export interface DispatchOffer {
  offer_id: string;
  order_id: string;
  attempt: number;
  rider_id: string;
  status: OfferStatus;
  distance_km: number | null;
  score: number | null;
  batched_with: string | null;
  surge_factor: number | null;
  radius_km: number | null;
  created_at: string;
  expires_at: string;
  responded_at: string | null;
  seconds_to_response: number | null;
  candidates: DispatchCandidate[];
}

export interface OrderDispatch {
  order_id: string;
  status: OrderStatus;
  rider_id: string | null;
  batched_with: string | null;
  dispatch_attempts: number;
  no_rider_rounds_logged: number;
  ready_at: string | null;
  assigned_at: string | null;
  seconds_ready_to_assigned: number | null;
  offer_timeout_seconds: number;
  offers: DispatchOffer[];
}

export interface OpsConfig {
  dispatch: {
    offer_timeout_seconds: number;
    radius_km: number;
    max_radius_km: number;
    rider_offline_after_seconds: number;
    default_rider_capacity: number;
  };
  batching: { enabled: boolean; max_pickup_gap_km: number; max_detour_km: number; bonus_km: number };
  surge: { enabled: boolean; threshold: number };
  rate_limits_per_minute: { enabled: boolean; api: number; location_pings: number; auth: number };
  eta_model: { rider_speed_kmph: number; road_factor: number };
  ai_support_provider: string;
}
