import { describe, expect, it } from "vitest";
import { formatMoney } from "./format";

describe("formatMoney", () => {
  it("keeps every digit of an 18-digit ledger amount (no float conversion)", () => {
    // As a JS number this would print 12.345.678.901.234.568 (float rounding).
    expect(formatMoney("12345678901234567.89", "USD")).toContain("12.345.678.901.234.567,89");
  });

  it("uses the currency's minor units: VND has no decimals", () => {
    const formatted = formatMoney("27432000", "VND");
    expect(formatted).toContain("27.432.000");
    expect(formatted).not.toContain(",");
  });

  it("returns non-numeric input unchanged instead of rendering NaN", () => {
    expect(formatMoney("N/A", "USD")).toBe("N/A");
  });
});
