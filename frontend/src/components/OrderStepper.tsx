import { Bike, Check, ChefHat, CircleDot, PackageCheck, XCircle } from "lucide-react";
import { clock } from "../lib/format";
import type { OrderStatus } from "../lib/types";
import { cx } from "../lib/cx";

const STEPS: { status: OrderStatus; label: string; at: string; icon: typeof Check }[] = [
  { status: "PLACED", label: "Placed", at: "created_at", icon: CircleDot },
  { status: "ACCEPTED", label: "Preparing", at: "accepted_at", icon: ChefHat },
  { status: "READY", label: "Ready", at: "ready_at", icon: PackageCheck },
  { status: "PICKED_UP", label: "On the way", at: "picked_up_at", icon: Bike },
  { status: "DELIVERED", label: "Delivered", at: "delivered_at", icon: Check },
];

/** Horizontal progress through the order state machine, with the time each step happened. */
export function OrderStepper({ status, timestamps }: { status: OrderStatus; timestamps: Record<string, string | null> }) {
  if (status === "CANCELLED") {
    return (
      <div className="flex items-center gap-2 rounded-lg bg-rose-50 px-3 py-2 text-sm font-medium text-rose-700">
        <XCircle className="size-4" /> Cancelled {timestamps.cancelled_at ? `at ${clock(timestamps.cancelled_at)}` : ""}
      </div>
    );
  }
  const currentIndex = STEPS.findIndex((s) => s.status === status);
  return (
    <ol className="grid grid-cols-5 gap-1">
      {STEPS.map((step, i) => {
        const done = i < currentIndex || status === "DELIVERED";
        const active = i === currentIndex && status !== "DELIVERED";
        const Icon = step.icon;
        return (
          <li key={step.status} className="flex flex-col items-center text-center">
            <div className="flex w-full items-center">
              <div className={cx("h-0.5 flex-1", i === 0 ? "invisible" : i <= currentIndex ? "bg-brand-500" : "bg-slate-200")} />
              <span
                className={cx(
                  "flex size-8 items-center justify-center rounded-full ring-2 transition-colors",
                  done && "bg-brand-500 text-white ring-brand-500",
                  active && "bg-white text-brand-600 ring-brand-500",
                  !done && !active && "bg-white text-slate-300 ring-slate-200",
                )}
              >
                <Icon className="size-4" />
              </span>
              <div
                className={cx("h-0.5 flex-1", i === STEPS.length - 1 ? "invisible" : i < currentIndex ? "bg-brand-500" : "bg-slate-200")}
              />
            </div>
            <span className={cx("mt-2 text-xs font-medium", done || active ? "text-slate-900" : "text-slate-500")}>{step.label}</span>
            <span className="text-[11px] text-slate-500 tabular-nums">{timestamps[step.at] ? clock(timestamps[step.at]) : "\u00a0"}</span>
          </li>
        );
      })}
    </ol>
  );
}
