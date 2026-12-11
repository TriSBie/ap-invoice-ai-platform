import { randomBytes, scrypt, timingSafeEqual } from "node:crypto";

/**
 * Password hashing with Node's built-in scrypt (no native add-on to build).
 * Encoded as scrypt$N$r$p$salt$hash (base64url) so parameters can be raised later
 * without invalidating existing hashes.
 */
interface ScryptParams {
  readonly N: number;
  readonly r: number;
  readonly p: number;
}

// OWASP Password Storage Cheat Sheet: N=2^15, r=8, p=3 (32 MiB per hash).
const DEFAULT_PARAMS: ScryptParams = { N: 2 ** 15, r: 8, p: 3 };
const KEY_LENGTH = 32;
const SALT_LENGTH = 16;
const MAX_MEMORY_BYTES = 128 * 1024 * 1024;
const PREFIX = "scrypt";

interface ParsedHash {
  readonly params: ScryptParams;
  readonly salt: Buffer;
  readonly key: Buffer;
}

function deriveKey(password: string, salt: Buffer, params: ScryptParams): Promise<Buffer> {
  return new Promise((resolve, reject) => {
    const options = { N: params.N, r: params.r, p: params.p, maxmem: MAX_MEMORY_BYTES };
    // NFKC: the same visible password typed on different keyboards yields the same bytes.
    scrypt(password.normalize("NFKC"), salt, KEY_LENGTH, options, (error, key) => {
      if (error) reject(error);
      else resolve(key);
    });
  });
}

function parseHash(encoded: string): ParsedHash | null {
  const [prefix, n, r, p, salt, key, ...rest] = encoded.split("$");
  if (prefix !== PREFIX || rest.length > 0 || salt === undefined || key === undefined) return null;
  const params = { N: Number(n), r: Number(r), p: Number(p) };
  const isPowerOfTwo =
    Number.isInteger(params.N) && params.N > 1 && (params.N & (params.N - 1)) === 0;
  const withinMemory = 128 * params.N * params.r <= MAX_MEMORY_BYTES / 2;
  const validCost =
    Number.isInteger(params.r) && params.r >= 1 && Number.isInteger(params.p) && params.p >= 1;
  if (!isPowerOfTwo || !withinMemory || !validCost || params.p > 16) return null;
  const saltBytes = Buffer.from(salt, "base64url");
  const keyBytes = Buffer.from(key, "base64url");
  if (saltBytes.length < SALT_LENGTH || keyBytes.length !== KEY_LENGTH) return null;
  return { params, salt: saltBytes, key: keyBytes };
}

export function isPasswordHash(encoded: string): boolean {
  return parseHash(encoded) !== null;
}

export async function hashPassword(password: string): Promise<string> {
  const salt = randomBytes(SALT_LENGTH);
  const key = await deriveKey(password, salt, DEFAULT_PARAMS);
  const { N, r, p } = DEFAULT_PARAMS;
  return [PREFIX, N, r, p, salt.toString("base64url"), key.toString("base64url")].join("$");
}

/** Constant-time comparison; a malformed hash never matches. */
export async function verifyPassword(password: string, encoded: string): Promise<boolean> {
  const parsed = parseHash(encoded);
  if (!parsed) return false;
  const key = await deriveKey(password, parsed.salt, parsed.params);
  return timingSafeEqual(key, parsed.key);
}
