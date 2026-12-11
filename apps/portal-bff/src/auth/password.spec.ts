import { describe, expect, it } from "vitest";
import { hashPassword, isPasswordHash, verifyPassword } from "./password.js";

describe("password hashing", () => {
  it("verifies the original password and rejects a different one", async () => {
    const hash = await hashPassword("correct horse battery");

    expect(isPasswordHash(hash)).toBe(true);
    await expect(verifyPassword("correct horse battery", hash)).resolves.toBe(true);
    await expect(verifyPassword("correct horse batterz", hash)).resolves.toBe(false);
  });

  it("salts every hash, so equal passwords do not produce equal hashes", async () => {
    const [first, second] = await Promise.all([
      hashPassword("same password"),
      hashPassword("same password"),
    ]);

    expect(first).not.toBe(second);
  });

  it("never matches a malformed or tampered hash", async () => {
    const hash = await hashPassword("correct horse battery");
    const parts = hash.split("$");
    const memoryBomb = ["scrypt", String(2 ** 24), ...parts.slice(2)].join("$");

    expect(isPasswordHash(memoryBomb)).toBe(false);
    expect(isPasswordHash("plain-text-password")).toBe(false);
    await expect(verifyPassword("correct horse battery", memoryBomb)).resolves.toBe(false);
  });
});
