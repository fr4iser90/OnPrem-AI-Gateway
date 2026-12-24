"""Central cost engine — the only place with cost formulas, rounding, and labels.

Costs are transparency estimates (energy equivalents), not billing. The tariff
in effect is snapshotted onto each usage event when it is written, so a later
price change never reprices history. Templates and exports must call helpers
here instead of re-implementing the formula.
"""

from __future__ import annotations

DEFAULT_PRICE_PER_KWH = 0.30
MAX_PRICE_PER_KWH = 10.0
DEFAULT_CURRENCY = "EUR"

# code → display symbol (prefix). CHF keeps its code as the symbol.
CURRENCIES: dict[str, str] = {"EUR": "€", "USD": "$", "CHF": "CHF"}

# Measurement status for cost display (UsageEvent.cost_status, 0.4.x PR 2).
# metered = sidecar samples; estimated = TDP/token fallback; unavailable = no data.
STATUS_METERED = "metered"
STATUS_ESTIMATED = "estimated"
STATUS_UNAVAILABLE = "unavailable"

STATUS_LABELS: dict[str, str] = {
    STATUS_METERED: "Measured",
    STATUS_ESTIMATED: "Estimated",
    STATUS_UNAVAILABLE: "No metering data",
}


def normalize_currency(raw: str | None) -> str:
    """Uppercase/trim an admin-entered currency code; unknown falls back to EUR."""
    code = (raw or "").strip().upper()
    return code if code in CURRENCIES else DEFAULT_CURRENCY


def currency_symbol(currency: str | None) -> str:
    return CURRENCIES[normalize_currency(currency)]


def clamp_price_per_kwh(raw: str | float | None) -> float:
    """Parse + clamp the admin tariff; garbage or NaN falls back to the default."""
    if raw is None:
        return DEFAULT_PRICE_PER_KWH
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return DEFAULT_PRICE_PER_KWH
    if value != value:  # NaN
        return DEFAULT_PRICE_PER_KWH
    return max(0.0, min(MAX_PRICE_PER_KWH, value))


def estimate_cost(watt_hours: float | None, price_per_kwh: float) -> float | None:
    """Cost equivalent = Wh / 1000 × price. None when there is no measurement."""
    if watt_hours is None or watt_hours < 0:
        return None
    return watt_hours / 1000.0 * max(0.0, price_per_kwh)


def format_money(amount: float | None, currency: str | None = DEFAULT_CURRENCY) -> str:
    """Display formatting only — stored values keep full precision.

    Adaptive decimals: sub-cent values get 4 places so €0.0034 stays visible
    instead of rounding to €0.00. None renders as an em dash — never a
    fabricated zero.
    """
    if amount is None:
        return "—"
    symbol = currency_symbol(currency)
    sign = "-" if amount < 0 else ""
    value = abs(amount)
    places = 4 if 0 < value < 0.01 else 2
    return f"{sign}{symbol}{value:.{places}f}"


def format_cost(
    amount: float | None,
    status: str | None,
    currency: str | None = DEFAULT_CURRENCY,
) -> str:
    """Cost cell text with confidence badge.

    metered → the value; estimated → "≈ value"; unavailable / missing
    measurement → an em dash (never a fabricated zero).
    """
    if amount is None or not status or status == STATUS_UNAVAILABLE:
        return "—"
    text = format_money(amount, currency)
    return f"≈ {text}" if status == STATUS_ESTIMATED else text


def energy_value(watt_hours: float | None) -> str:
    """Numeric part of the energy display — unit comes from energy_unit().

    Adaptive decimals like format_money: kWh gets 3 places, Wh 1 place at
    >= 10 Wh and 2 below (0.25 Wh stays "0.25", not "0.2"). Display-only —
    stored values stay in Wh. None renders as an em dash.
    """
    if watt_hours is None:
        return "—"
    if abs(watt_hours) >= 1000:
        return f"{watt_hours / 1000:.3f}"
    if abs(watt_hours) >= 10:
        return f"{watt_hours:.1f}"
    return f"{watt_hours:.2f}"


def energy_unit(watt_hours: float | None) -> str:
    """Wh below 1 kWh, kWh at/above (9 347 Wh → 9.347 kWh)."""
    if watt_hours is None:
        return ""
    return "kWh" if abs(watt_hours) >= 1000 else "Wh"


def format_energy(watt_hours: float | None) -> str:
    """Human energy units including the unit: `9.347 kWh` / `224.4 Wh`."""
    if watt_hours is None:
        return "—"
    return f"{energy_value(watt_hours)} {energy_unit(watt_hours)}"


def price_snapshot(auth) -> tuple[float, str, int]:
    """(price_per_kwh, currency, pricing_version) with sane fallbacks.

    Used by the usage-event write path (PR 2) so a missing/legacy settings row
    can never produce a broken snapshot.
    """
    price = clamp_price_per_kwh(getattr(auth, "price_per_kwh", None))
    currency = normalize_currency(getattr(auth, "currency", None))
    version = int(getattr(auth, "pricing_version", 1) or 1)
    return price, currency, version