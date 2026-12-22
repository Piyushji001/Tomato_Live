import { describe, expect, it } from "vitest";
import type { DispatchOffer } from "../lib/types";
import { EMPTY_CART, MAX_QUANTITY, cartLines, cartTotal, itemCount, withQuantity } from "./customer/cart";
import { offerOutcome } from "./ops/dispatchMeta";
import { menuProblem, toDrafts, toMenuItems } from "./restaurant/menuDraft";

const MENU = [
  { id: "m1", name: "Pizza", price: 249 },
  { id: "m2", name: "Coffee", price: 99 },
];

describe("cart", () => {
  it("totals lines in menu order", () => {
    const cart = withQuantity(withQuantity(EMPTY_CART, "r1", "m2", 1), "r1", "m1", 2);
    const lines = cartLines(cart, MENU);
    expect(lines.map((l) => l.item.id)).toEqual(["m1", "m2"]);
    expect(cartTotal(lines)).toBe(597);
    expect(itemCount(cart)).toBe(3);
  });

  it("starts a fresh cart when switching restaurant", () => {
    const cart = withQuantity(withQuantity(EMPTY_CART, "r1", "m1", 2), "r2", "x", 1);
    expect(cart).toEqual({ restaurantId: "r2", quantities: { x: 1 } });
  });

  it("caps quantities and empties when the last item is removed", () => {
    expect(withQuantity(EMPTY_CART, "r1", "m1", 999).quantities.m1).toBe(MAX_QUANTITY);
    expect(withQuantity(withQuantity(EMPTY_CART, "r1", "m1", 1), "r1", "m1", 0)).toEqual(EMPTY_CART);
  });

  it("drops dishes that left the menu", () => {
    expect(cartLines(withQuantity(EMPTY_CART, "r1", "gone", 1), MENU)).toEqual([]);
  });
});

describe("menu editor", () => {
  it("round-trips a menu and trims names", () => {
    expect(toMenuItems(toDrafts(MENU))).toEqual(MENU);
    expect(toMenuItems([{ name: " Dosa ", price: "119.5" }])).toEqual([{ name: "Dosa", price: 119.5 }]);
  });

  it("explains why a menu cannot be saved", () => {
    expect(menuProblem([{ name: " ", price: "1" }])).toMatch(/name/);
    expect(menuProblem([{ name: "Dosa", price: "" }])).toMatch(/price/);
    expect(menuProblem([{ name: "Dosa", price: "-1" }])).toMatch(/price/);
    const twins = [
      { name: "Dosa", price: "1" },
      { name: "dosa", price: "2" },
    ];
    expect(menuProblem(twins)).toMatch(/different/);
    expect(menuProblem(toDrafts(MENU))).toBeNull();
  });
});

describe("dispatch outcome text", () => {
  const offer: DispatchOffer = {
    offer_id: "o",
    order_id: "x",
    attempt: 1,
    rider_id: "r",
    status: "PENDING",
    distance_km: 1,
    score: 1,
    batched_with: null,
    surge_factor: 1,
    radius_km: 5,
    created_at: "2026-12-22T10:00:00Z",
    expires_at: "2026-12-22T10:00:30Z",
    responded_at: null,
    seconds_to_response: null,
    candidates: [],
  };

  it("counts down pending offers", () => {
    expect(offerOutcome(offer, Date.parse("2026-12-22T10:00:10Z"))).toBe("waiting for answer · 20s left");
  });

  it("tells a full timeout from a rider going offline", () => {
    expect(offerOutcome({ ...offer, status: "EXPIRED", seconds_to_response: 30.1 }, 0, 30)).toBe("no answer in 30s → next rider");
    expect(offerOutcome({ ...offer, status: "EXPIRED", seconds_to_response: 12 }, 0, 30)).toMatch(/went offline/);
  });

  it("reports accepts and declines with their response time", () => {
    expect(offerOutcome({ ...offer, status: "ACCEPTED", seconds_to_response: 4.21 }, 0, 30)).toBe("accepted in 4.2s");
    expect(offerOutcome({ ...offer, status: "REJECTED", seconds_to_response: 1 }, 0, 30)).toMatch(/declined in 1.0s/);
  });
});
