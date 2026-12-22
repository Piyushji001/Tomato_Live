import type { Tone } from "../../lib/format";
import type { DispatchOffer, OfferStatus } from "../../lib/types";

export const OFFER_META: Record<OfferStatus, { label: string; tone: Tone }> = {
  PENDING: { label: "Waiting", tone: "blue" },
  ACCEPTED: { label: "Accepted", tone: "green" },
  EXPIRED: { label: "Timed out", tone: "amber" },
  REJECTED: { label: "Declined", tone: "slate" },
  CANCELLED: { label: "Cancelled", tone: "red" },
};

function secs(value: number | null): string {
  return value == null ? "" : `${value < 10 ? value.toFixed(1) : Math.round(value)}s`;
}

/** One-line outcome of an offer, e.g. "accepted in 4.2s" or "no answer in 30s → next rider". */
export function offerOutcome(offer: DispatchOffer, now: number, timeoutSeconds?: number): string {
  switch (offer.status) {
    case "ACCEPTED":
      return `accepted in ${secs(offer.seconds_to_response)}`;
    case "REJECTED":
      return `declined in ${secs(offer.seconds_to_response)} → next rider`;
    case "EXPIRED": {
      const waited = offer.seconds_to_response;
      const fullWindow = timeoutSeconds != null && waited != null && waited >= timeoutSeconds - 0.5;
      return fullWindow || waited == null
        ? `no answer in ${secs(timeoutSeconds ?? waited)} → next rider`
        : `expired after ${secs(waited)} (rider went offline) → next rider`;
    }
    case "CANCELLED":
      return "withdrawn (order cancelled or taken)";
    case "PENDING": {
      const left = Math.max(0, (new Date(offer.expires_at).getTime() - now) / 1000);
      return `waiting for answer · ${Math.ceil(left)}s left`;
    }
  }
}
