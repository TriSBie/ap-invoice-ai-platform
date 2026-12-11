import { hashPassword } from "../auth/password.js";

/**
 * Prints a scrypt hash for the portal users file.
 * Reads the password from stdin so it never lands in shell history or the process list:
 *   echo "my long password" | npm run --silent hash-password
 */
const MIN_PASSWORD_LENGTH = 12;

const chunks: Buffer[] = [];
for await (const chunk of process.stdin) chunks.push(chunk as Buffer);
const password = Buffer.concat(chunks)
  .toString("utf8")
  .replace(/\r?\n$/, "");

if (password.length < MIN_PASSWORD_LENGTH) {
  console.error(`Password must be at least ${String(MIN_PASSWORD_LENGTH)} characters`);
  process.exitCode = 1;
} else {
  console.log(await hashPassword(password));
}
