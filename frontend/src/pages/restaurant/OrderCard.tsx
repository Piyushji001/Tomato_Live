import type { ReactNode } from "react";
import { itemsSummary, money, relativeTime, shortId } from "../../lib/format";
import type { Order } from "../../lib/types";

/** One order on the restaurant board. Column-specific details go in `children`, buttons in `actions`. */
export function OrderCard({
  order,
  customerName,
  now,
  badge,
  children,
  actions,
}: {
  order: Order;
  customerName: string;
  now: number;
  badge?: ReactNode;
  children?: ReactNode;
  actions?: ReactNode;
}) {
  return (
    <article className="rounded-lg border border-slate-200 bg-white p-3.5 shadow-card" aria-label={`Order ${shortId(order.id)}`}>
      <div className="flex items-center justify-between gap-2">
        <span className="font-mono text-xs font-semibold text-slate-900">#{shortId(order.id)}</span>
        <span className="text-[11px] text-slate-500 tabular-nums">{relativeTime(order.created_at, now)}</span>
      </div>
      <div className="mt-1.5 flex items-center justify-between gap-2">
        <span className="truncate text-sm font-medium text-slate-800">{customerName}</span>
        <span className="shrink-0 text-sm font-semibold text-slate-900 tabular-nums">{money(order.total)}</span>
      </div>
      <p className="mt-1 line-clamp-2 text-xs leading-relaxed text-slate-500">{itemsSummary(order.items)}</p>
      {badge && <div className="mt-2.5">{badge}</div>}
      {children && <div className="mt-3">{children}</div>}
      {actions && <div className="mt-3 flex flex-wrap gap-2 border-t border-slate-100 pt-3">{actions}</div>}
    </article>
  );
}
