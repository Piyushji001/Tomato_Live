import { CheckCircle2, Clock, ExternalLink, Layers, PackageCheck, Search, UserCheck, X } from "lucide-react";
import { useLayoutEffect, useRef, type ReactNode } from "react";
import { Link } from "react-router";
import { Badge, ErrorNote, Spinner, StatusBadge } from "../../components/ui";
import { api } from "../../lib/api";
import { cx } from "../../lib/cx";
import { clockSeconds, km, seconds, shortId } from "../../lib/format";
import { usePolling, useNow } from "../../lib/hooks";
import type { DispatchOffer, OrderDispatch } from "../../lib/types";
import { OFFER_META, offerOutcome } from "./dispatchMeta";

function sinceReady(ready: string | null, at: string | null): string {
  if (!ready || !at) return "";
  const s = (new Date(at).getTime() - new Date(ready).getTime()) / 1000;
  return `+${s < 10 ? s.toFixed(1) : Math.round(s)}s`;
}

const DOT: Record<string, string> = {
  green: "bg-emerald-500 ring-emerald-100",
  amber: "bg-amber-500 ring-amber-100",
  slate: "bg-slate-400 ring-slate-100",
  blue: "bg-sky-500 ring-sky-100",
  red: "bg-rose-500 ring-rose-100",
};

function TimelineItem({ dot, title, time, children }: { dot: string; title: ReactNode; time?: string; children?: ReactNode }) {
  return (
    <li className="group relative pb-6 pl-8 last:pb-0">
      <span className="absolute top-1.5 bottom-0 left-[7px] w-px bg-slate-300 group-last:hidden" aria-hidden="true" />
      <span className={cx("absolute top-1 left-0 size-[15px] rounded-full ring-4", dot)} aria-hidden="true" />
      <div className="flex items-baseline justify-between gap-3">
        <div className="min-w-0 text-sm font-medium text-slate-900">{title}</div>
        {time && <span className="shrink-0 text-xs text-slate-500 tabular-nums">{time}</span>}
      </div>
      {children && <div className="mt-1.5">{children}</div>}
    </li>
  );
}

function CandidateTable({ offer, riderName }: { offer: DispatchOffer; riderName: (id: string) => string }) {
  if (offer.candidates.length === 0) {
    return <p className="text-xs text-slate-500">Ranking not recorded for this offer.</p>;
  }
  return (
    <div className="overflow-hidden rounded-lg ring-1 ring-slate-200">
      <table className="w-full text-xs">
        <caption className="sr-only">Riders ranked by the dispatcher for offer {offer.attempt}</caption>
        <thead className="bg-slate-50 text-[11px] text-slate-500">
          <tr>
            <th scope="col" className="px-2.5 py-1.5 text-left font-medium">
              #
            </th>
            <th scope="col" className="px-2.5 py-1.5 text-left font-medium">
              Rider
            </th>
            <th scope="col" className="px-2.5 py-1.5 text-right font-medium">
              Distance
            </th>
            <th scope="col" className="px-2.5 py-1.5 text-right font-medium">
              Score
            </th>
          </tr>
        </thead>
        <tbody className="divide-y divide-slate-100">
          {offer.candidates.slice(0, 6).map((c, i) => {
            const chosen = c.rider_id === offer.rider_id;
            return (
              <tr key={c.rider_id} className={cx(chosen && "bg-emerald-50/70")}>
                <td className="px-2.5 py-1.5 text-slate-500 tabular-nums">{i + 1}</td>
                <td className="px-2.5 py-1.5">
                  <span className="flex items-center gap-1.5">
                    <span className={cx("truncate", chosen ? "font-medium text-slate-900" : "text-slate-600")}>
                      {riderName(c.rider_id)}
                    </span>
                    {chosen && <CheckCircle2 className="size-3.5 shrink-0 text-emerald-500" aria-label="offered" />}
                    {c.batched_with && <Layers className="size-3.5 shrink-0 text-violet-500" aria-label="batching bonus" />}
                  </span>
                </td>
                <td className="px-2.5 py-1.5 text-right text-slate-600 tabular-nums">{km(c.distance_km)}</td>
                <td className="px-2.5 py-1.5 text-right font-medium text-slate-900 tabular-nums">{c.score?.toFixed(2) ?? "-"}</td>
              </tr>
            );
          })}
        </tbody>
      </table>
      {offer.candidates.length > 6 && (
        <p className="border-t border-slate-100 bg-slate-50 px-2.5 py-1 text-[11px] text-slate-500">
          +{offer.candidates.length - 6} more riders ranked
        </p>
      )}
    </div>
  );
}

function Explainer({ data, riderName }: { data: OrderDispatch; riderName: (id: string) => string }) {
  const now = useNow(1000);
  const assignedTo = data.rider_id ? riderName(data.rider_id) : null;
  const pending = data.offers.find((o) => o.status === "PENDING") ?? null;
  return (
    <>
      <dl className="grid grid-cols-3 gap-2 text-center">
        <div className="rounded-lg bg-slate-50 px-2 py-2">
          <dt className="text-[11px] font-medium text-slate-500">Ready → assigned</dt>
          <dd className="mt-0.5 text-base font-semibold text-slate-900 tabular-nums">{seconds(data.seconds_ready_to_assigned)}</dd>
        </div>
        <div className="rounded-lg bg-slate-50 px-2 py-2">
          <dt className="text-[11px] font-medium text-slate-500">Offers made</dt>
          <dd className="mt-0.5 text-base font-semibold text-slate-900 tabular-nums">{data.offers.length}</dd>
        </div>
        <div className="rounded-lg bg-slate-50 px-2 py-2">
          <dt className="text-[11px] font-medium text-slate-500">Offer window</dt>
          <dd className="mt-0.5 text-base font-semibold text-slate-900 tabular-nums">{data.offer_timeout_seconds}s</dd>
        </div>
      </dl>

      <ol className="mt-6">
        <TimelineItem dot={DOT.blue} title="Marked ready by the restaurant" time={clockSeconds(data.ready_at)}>
          <p className="text-xs text-slate-500">Dispatch job queued; the worker searches for the nearest free rider.</p>
        </TimelineItem>

        {data.offers.map((offer, index) => {
          const meta = OFFER_META[offer.status];
          return (
            <TimelineItem
              key={offer.offer_id}
              dot={DOT[meta.tone] ?? DOT.slate}
              time={sinceReady(data.ready_at, offer.created_at)}
              title={
                <span className="flex flex-wrap items-center gap-2">
                  Offer {index + 1} → {riderName(offer.rider_id)}
                  <Badge tone={meta.tone}>{meta.label}</Badge>
                  {offer.batched_with && (
                    <Badge tone="violet">
                      <Layers className="size-3" /> Batched with #{shortId(offer.batched_with)}
                    </Badge>
                  )}
                </span>
              }
            >
              <p className="mb-2 text-xs text-slate-500">
                Dispatch round {offer.attempt} · {km(offer.distance_km)} from the restaurant
                {offer.score != null && ` · score ${offer.score.toFixed(2)}`}
                {offer.surge_factor != null && offer.surge_factor > 1 && ` · demand ${offer.surge_factor.toFixed(1)}×`} ·{" "}
                <span className={cx(offer.status === "ACCEPTED" ? "font-medium text-emerald-700" : "text-slate-600")}>
                  {offerOutcome(offer, now, data.offer_timeout_seconds)}
                </span>
              </p>
              <CandidateTable offer={offer} riderName={riderName} />
            </TimelineItem>
          );
        })}

        {assignedTo ? (
          <TimelineItem
            dot={DOT.green}
            time={sinceReady(data.ready_at, data.assigned_at)}
            title={
              <span className="flex items-center gap-1.5">
                <UserCheck className="size-4 text-emerald-600" /> Assigned to {assignedTo}
              </span>
            }
          >
            <p className="text-xs text-slate-500">
              {data.seconds_ready_to_assigned != null && `Ready → assigned in ${seconds(data.seconds_ready_to_assigned)}. `}
              The accept is a conditional UPDATE under a row lock, so no second rider can win.
            </p>
          </TimelineItem>
        ) : pending ? (
          <TimelineItem
            dot={DOT.blue}
            title={
              <span className="flex items-center gap-1.5">
                <Clock className="size-4 text-sky-600" /> Waiting for {riderName(pending.rider_id)} to answer
              </span>
            }
          >
            <p className="text-xs text-slate-500">
              {Math.max(0, Math.ceil((new Date(pending.expires_at).getTime() - now) / 1000))}s left. With no answer in{" "}
              {data.offer_timeout_seconds}s the offer expires and the next nearest rider is asked.
            </p>
          </TimelineItem>
        ) : data.status === "READY" ? (
          <TimelineItem
            dot={DOT.amber}
            title={
              <span className="flex items-center gap-1.5">
                <Search className="size-4 text-amber-600" /> Still searching
              </span>
            }
          >
            <p className="text-xs text-slate-500">
              {data.dispatch_attempts} dispatch rounds so far
              {data.no_rider_rounds_logged > 0 && `; ${data.no_rider_rounds_logged} logged with no free rider in range`}. Retries run every
              few seconds.
            </p>
          </TimelineItem>
        ) : (
          <TimelineItem
            dot={DOT.slate}
            title={
              <span className="flex items-center gap-1.5">
                <PackageCheck className="size-4 text-slate-500" /> No rider assigned
              </span>
            }
          >
            <p className="text-xs text-slate-500">The order left dispatch without an assignment.</p>
          </TimelineItem>
        )}
      </ol>
    </>
  );
}

/** Slide-over panel explaining one order's dispatch: every offer, the ranking behind it and the outcome. */
export function DispatchDrawer({
  token,
  orderId,
  riderName,
  onClose,
}: {
  token: string;
  orderId: string;
  riderName: (id: string) => string;
  onClose: () => void;
}) {
  const { data, error, loading } = usePolling(() => api.ops.orderDispatch(token, orderId), 2000, `${token}:${orderId}`);
  const dialogRef = useRef<HTMLDialogElement>(null);

  // A native modal <dialog> gives us the focus trap, Escape and focus restoration on close.
  // Layout effect: its cleanup runs while the element is still in the DOM, which close() needs to restore focus.
  useLayoutEffect(() => {
    const dialog = dialogRef.current;
    if (!dialog) return;
    const { overflow } = document.body.style;
    document.body.style.overflow = "hidden";
    dialog.showModal();
    return () => {
      dialog.close();
      document.body.style.overflow = overflow;
    };
  }, []);

  return (
    <dialog
      ref={dialogRef}
      aria-labelledby="dispatch-drawer-title"
      onCancel={(e) => {
        e.preventDefault(); // Escape: let React unmount it
        onClose();
      }}
      onClick={(e) => {
        if (e.target === e.currentTarget) onClose(); // the backdrop
      }}
      className="m-0 ml-auto h-dvh max-h-none w-full max-w-xl bg-white p-0 shadow-pop backdrop:bg-slate-900/30"
    >
      <div className="flex h-full flex-col">
        <header className="flex items-start justify-between gap-3 border-b border-slate-100 px-6 py-4">
          <div className="min-w-0">
            <p className="text-xs font-semibold tracking-wider text-brand-600 uppercase">Dispatch explainer</p>
            <h2 id="dispatch-drawer-title" className="mt-0.5 flex flex-wrap items-center gap-2 text-lg font-semibold text-slate-900">
              Order <span className="font-mono text-base">#{shortId(orderId)}</span>
              {data && <StatusBadge status={data.status} />}
            </h2>
          </div>
          <button
            type="button"
            onClick={onClose}
            aria-label="Close dispatch explainer"
            className="rounded-lg p-1.5 text-slate-500 hover:bg-slate-100 hover:text-slate-700 focus-visible:outline-2 focus-visible:outline-brand-500"
          >
            <X className="size-5" />
          </button>
        </header>

        <div className="flex-1 overflow-y-auto px-6 py-5">
          {loading && !data ? (
            <div className="flex justify-center py-16">
              <Spinner />
            </div>
          ) : error && !data ? (
            <ErrorNote error={error} />
          ) : data ? (
            data.ready_at ? (
              <Explainer data={data} riderName={riderName} />
            ) : (
              <div className="flex flex-col items-center py-12 text-center">
                <Clock className="size-6 text-slate-500" />
                <p className="mt-3 text-sm font-medium text-slate-900">Not ready yet</p>
                <p className="mt-1 max-w-xs text-sm text-slate-500">Dispatch starts when the restaurant marks the order ready.</p>
              </div>
            )
          ) : null}
        </div>

        <footer className="flex items-center justify-between gap-3 border-t border-slate-100 px-6 py-3 text-xs text-slate-500">
          <span>Ranking = distance to the restaurant, minus the batching bonus.</span>
          <Link to={`/orders/${orderId}`} className="inline-flex shrink-0 items-center gap-1 font-medium text-brand-600 hover:underline">
            Order page <ExternalLink className="size-3.5" />
          </Link>
        </footer>
      </div>
    </dialog>
  );
}
