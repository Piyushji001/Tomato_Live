import type { OrderStatus, PaymentStatus } from "./types";

const inr = new Intl.NumberFormat("en-IN", { style: "currency", currency: "INR", maximumFractionDigits: 0 });

export function money(value: number | null | undefined): string {
  return value == null ? "-" : inr.format(value);
}

export function shortId(id: string | null | undefined): string {
  return id ? id.slice(0, 8) : "-";
}

export function clock(iso: string | null | undefined): string {
  if (!iso) return "-";
  return new Date(iso).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
}

export function clockSeconds(iso: string | null | undefined): string {
  if (!iso) return "-";
  return new Date(iso).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit" });
}

export function relativeTime(iso: string | null | undefined, now = Date.now()): string {
  if (!iso) return "-";
  const diff = Math.round((now - new Date(iso).getTime()) / 1000);
  if (diff < 5) return "just now";
  if (diff < 60) return `${diff}s ago`;
  if (diff < 3600) return `${Math.floor(diff / 60)}m ago`;
  return `${Math.floor(diff / 3600)}h ago`;
}

/** 412 -> "7 min", 30 -> "< 1 min". */
export function etaText(seconds: number | null | undefined): string {
  if (seconds == null) return "-";
  if (seconds <= 0) return "Arrived";
  if (seconds < 60) return "< 1 min";
  return `${Math.round(seconds / 60)} min`;
}

export function km(value: number | null | undefined): string {
  if (value == null) return "-";
  return value < 1 ? `${Math.round(value * 1000)} m` : `${value.toFixed(1)} km`;
}

export function seconds(value: number | null | undefined): string {
  if (value == null) return "-";
  if (value < 60) return `${value.toFixed(1)}s`;
  return `${(value / 60).toFixed(1)} min`;
}

type Tone = "slate" | "blue" | "amber" | "violet" | "green" | "red" | "brand";

export const STATUS_META: Record<OrderStatus, { label: string; tone: Tone; description: string }> = {
  PLACED: { label: "Placed", tone: "slate", description: "Waiting for the restaurant" },
  ACCEPTED: { label: "Preparing", tone: "amber", description: "The kitchen is cooking your food" },
  READY: { label: "Ready", tone: "blue", description: "Food is ready, rider on the way to the restaurant" },
  PICKED_UP: { label: "On the way", tone: "violet", description: "Your rider is heading to you" },
  DELIVERED: { label: "Delivered", tone: "green", description: "Enjoy your meal" },
  CANCELLED: { label: "Cancelled", tone: "red", description: "This order was cancelled" },
};

export const PAYMENT_META: Record<PaymentStatus, { label: string; tone: Tone }> = {
  PENDING: { label: "Payment pending", tone: "amber" },
  PAID: { label: "Paid", tone: "green" },
  FAILED: { label: "Payment failed", tone: "red" },
  REFUND_REQUIRED: { label: "Refund due", tone: "red" },
};

export const ETA_STAGE_LABEL: Record<string, string> = {
  awaiting_restaurant: "Waiting for the restaurant",
  preparing: "Being prepared",
  finding_rider: "Finding a rider",
  rider_to_restaurant: "Rider heading to the restaurant",
  to_customer: "On the way to you",
  delivered: "Delivered",
  cancelled: "Cancelled",
};

export const TONE_CLASSES: Record<Tone, string> = {
  slate: "bg-slate-100 text-slate-700 ring-slate-200",
  blue: "bg-sky-50 text-sky-700 ring-sky-200",
  amber: "bg-amber-50 text-amber-800 ring-amber-200",
  violet: "bg-violet-50 text-violet-700 ring-violet-200",
  green: "bg-emerald-50 text-emerald-700 ring-emerald-200",
  red: "bg-rose-50 text-rose-700 ring-rose-200",
  brand: "bg-brand-50 text-brand-700 ring-brand-200",
};

/** "2× Margherita Pizza, 1× Cold Coffee" */
export function itemsSummary(items: { quantity: number; name: string }[]): string {
  return items.map((item) => `${item.quantity}× ${item.name}`).join(", ");
}

export type { Tone };
