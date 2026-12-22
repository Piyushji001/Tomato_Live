import { afterEach, describe, expect, it, vi } from "vitest";
import { ApiError, errorMessage, newIdempotencyKey, request } from "./api";
import { drivers, sample } from "./autopilot";
import { etaText, itemsSummary, km, money, relativeTime, seconds, shortId } from "./format";
import { bearing, haversineKm, moveTowards, randomPointNear } from "./geo";

const BLR = { lat: 12.9352, lng: 77.6245 };

afterEach(() => vi.unstubAllGlobals());

describe("geo", () => {
  it("measures great-circle distance", () => {
    expect(haversineKm(BLR, BLR)).toBe(0);
    expect(haversineKm({ lat: 0, lng: 0 }, { lat: 1, lng: 0 })).toBeCloseTo(111.2, 1);
  });

  it("moves part of the way, then snaps to the target", () => {
    const target = { lat: 12.9452, lng: 77.6245 };
    const half = moveTowards(BLR, target, haversineKm(BLR, target) / 2);
    expect(half.arrived).toBe(false);
    expect(half.position.lat).toBeCloseTo(12.9402, 4);
    expect(moveTowards(BLR, target, 100)).toEqual({ position: target, arrived: true });
  });

  it("computes compass bearings", () => {
    expect(bearing({ lat: 0, lng: 0 }, { lat: 1, lng: 0 })).toBeCloseTo(0);
    expect(bearing({ lat: 0, lng: 0 }, { lat: 0, lng: 1 })).toBeCloseTo(90);
  });

  it("places random points inside the requested radius", () => {
    for (let i = 0; i < 200; i++) expect(haversineKm(BLR, randomPointNear(BLR, 1.5))).toBeLessThanOrEqual(1.5001);
  });
});

describe("format", () => {
  it("formats ETA text", () => {
    expect([null, 0, 30, 412].map(etaText)).toEqual(["-", "Arrived", "< 1 min", "7 min"]);
  });

  it("formats distances, durations, money and ids", () => {
    expect([0.862, 1.94, null].map(km)).toEqual(["862 m", "1.9 km", "-"]);
    expect([4.23, 90, null].map(seconds)).toEqual(["4.2s", "1.5 min", "-"]);
    expect(money(1055)).toBe("₹1,055");
    expect(shortId("34123fff-aaaa")).toBe("34123fff");
  });

  it("formats relative times and item summaries", () => {
    const now = Date.parse("2026-12-22T10:00:00Z");
    const ago = (s: number) => relativeTime(new Date(now - s * 1000).toISOString(), now);
    expect([1, 42, 130, 7300].map(ago)).toEqual(["just now", "42s ago", "2m ago", "2h ago"]);
    expect(itemsSummary([{ quantity: 2, name: "Dosa" }])).toBe("2× Dosa");
  });
});

describe("api client", () => {
  it("turns the error envelope into an ApiError", async () => {
    const body = { error: { code: "OFFER_EXPIRED", message: "This offer has expired", details: null, request_id: "r1" } };
    vi.stubGlobal("fetch", () => Promise.resolve(new Response(JSON.stringify(body), { status: 409 })));
    const error = await request("/api/x").catch((e: unknown) => e);
    expect(error).toBeInstanceOf(ApiError);
    expect(error).toMatchObject({ status: 409, code: "OFFER_EXPIRED", requestId: "r1" });
    expect(errorMessage(error)).toBe("This offer has expired (OFFER_EXPIRED)");
  });

  it("reports an unreachable server and survives non-JSON errors", async () => {
    vi.stubGlobal("fetch", () => Promise.reject(new TypeError("failed")));
    await expect(request("/api/x")).rejects.toMatchObject({ code: "NETWORK_ERROR" });
    vi.stubGlobal("fetch", () => Promise.resolve(new Response("<html>bad gateway</html>", { status: 502 })));
    await expect(request("/api/x")).rejects.toMatchObject({ status: 502, code: "HTTP_502" });
  });

  it("creates unique idempotency keys even without crypto.randomUUID (plain http)", () => {
    vi.stubGlobal("crypto", { getRandomValues: crypto.getRandomValues.bind(crypto) });
    const keys = new Set(Array.from({ length: 50 }, newIdempotencyKey));
    expect(keys.size).toBe(50);
    expect([...keys][0]).toMatch(/^[0-9a-f]{32}$/);
  });
});

describe("autopilot helpers", () => {
  it("lets only one bot drive an actor at a time", () => {
    expect(drivers.claim("rider-1", "city")).toBe(true);
    expect(drivers.claim("rider-1", "rider screen")).toBe(false);
    drivers.release("rider-1", "rider screen"); // not the owner: no effect
    expect(drivers.ownerOf("rider-1")).toBe("city");
    drivers.release("rider-1", "city");
    expect(drivers.claim("rider-1", "rider screen")).toBe(true);
    drivers.release("rider-1", "rider screen");
  });

  it("samples distinct items without touching the source", () => {
    const source = [1, 2, 3, 4, 5];
    expect(new Set(sample(source, 3)).size).toBe(3);
    expect(source).toEqual([1, 2, 3, 4, 5]);
  });
});
