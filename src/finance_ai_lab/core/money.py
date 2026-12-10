from decimal import ROUND_HALF_UP, Context, Decimal
from enum import StrEnum

MONEY_QUANTUM = Decimal("0.01")
# Largest value that fits in PostgreSQL NUMERIC(18, 2): 16 integer digits + 2 decimals.
MAX_NUMERIC_18_2 = Decimal("9999999999999999.99")

# Precision is high enough for every value the API schemas accept (max_digits=18 per
# field, bounded line count), so quantize() can never raise InvalidOperation.
MONEY_CONTEXT = Context(prec=50, rounding=ROUND_HALF_UP)


class Currency(StrEnum):
    VND = "VND"
    USD = "USD"
    THB = "THB"


# ISO 4217 minor units: VND has no sub-unit in circulation, USD/THB use cents/satang.
CURRENCY_MINOR_UNITS: dict[Currency, int] = {
    Currency.VND: 0,
    Currency.USD: 2,
    Currency.THB: 2,
}


def currency_quantum(currency: Currency) -> Decimal:
    return Decimal(1).scaleb(-CURRENCY_MINOR_UNITS[currency])


def round_money(value: Decimal, quantum: Decimal = MONEY_QUANTUM) -> Decimal:
    """Financial rounding (ROUND_HALF_UP). Never use binary float for money."""
    return value.quantize(quantum, rounding=ROUND_HALF_UP, context=MONEY_CONTEXT)


def fits_currency(value: Decimal, currency: Currency) -> bool:
    """True when the amount has no more decimals than the currency allows (1000.00 VND ok)."""
    return value == round_money(value, currency_quantum(currency))


def fits_ledger_numeric_18_2(*values: Decimal) -> bool:
    """True when every value is finite and fits in non-negative PostgreSQL NUMERIC(18, 2)."""
    return all(v.is_finite() and Decimal("0") <= v <= MAX_NUMERIC_18_2 for v in values)
