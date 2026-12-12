const DECIMAL_STRING = /^-?\d+(\.\d+)?$/;

/**
 * Formats a backend Decimal (serialized as a string) without converting it to a float, so
 * 18-digit ledger amounts keep every digit. Intl applies the currency's ISO 4217 minor units.
 */
export function formatMoney(amount: string, currency: string): string {
  if (!DECIMAL_STRING.test(amount)) return amount;
  return new Intl.NumberFormat("vi-VN", { style: "currency", currency }).format(
    amount as Intl.StringNumericLiteral,
  );
}

export function formatDateTime(iso: string): string {
  return new Intl.DateTimeFormat("vi-VN", {
    dateStyle: "short",
    timeStyle: "short",
    timeZone: "Asia/Ho_Chi_Minh",
  }).format(new Date(iso));
}
