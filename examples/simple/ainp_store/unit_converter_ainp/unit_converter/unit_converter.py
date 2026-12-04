#!/usr/bin/env python3
"""unit_converter - an offline, deterministic command-line unit converter.

Supports three physical-quantity categories:

  * length  - pure ratio conversion anchored to the metre (m)
  * weight  - pure ratio (mass) conversion anchored to the kilogram (kg)
  * temperature - AFFINE conversion (offset, not ratio) between C / F / K

Design notes
------------
Length and weight are *ratio* quantities: every unit is expressed as an exact
number of base units (metres / kilograms), so a conversion is simply

    result = value * factor[from_unit] / factor[to_unit]

The anchor factors use the 1959 international definitions, which are EXACT:

  * 1 international inch  = 25.4 mm            (=> 0.0254 m)
  * 1 avoirdupois pound  = 0.453 592 37 kg    (exact)

Temperature is NOT a ratio quantity - Celsius and Fahrenheit have non-zero
offsets relative to the thermodynamic zero, so temperature MUST be converted
with affine formulas, never with a naive multiplicative factor:

    C -> F : F = C * 9/5 + 32
    C -> K : K = C + 273.15
    F -> K : K = (F - 32) * 5/9 + 273.15

The tool is fully offline and deterministic: no network access, no external
services, standard library only. Cross-category conversions (e.g. metres to
kilograms) and unknown units are rejected with clear error messages.
"""

from __future__ import annotations

import argparse
import sys

# ---------------------------------------------------------------------------
# Ratio unit tables. Each value is the size of one unit expressed in the
# category's base unit (metre for length, kilogram for weight). Conversions
# are exact ratios, so temperature is deliberately NOT in this structure.
# ---------------------------------------------------------------------------

LENGTH_UNITS = {
    "mm": 0.001,
    "cm": 0.01,
    "m": 1.0,
    "km": 1000.0,
    "in": 0.0254,           # exact: 1 in = 25.4 mm
    "ft": 0.3048,           # exact: 1 ft = 12 in = 0.3048 m
    "yd": 0.9144,           # exact: 1 yd = 3 ft = 0.9144 m
    "mi": 1609.344,         # exact: 1 mi = 1760 yd = 1609.344 m
}

WEIGHT_UNITS = {
    "mg": 0.000001,
    "g": 0.001,
    "kg": 1.0,
    "t": 1000.0,            # metric tonne
    "oz": 0.028349523125,   # exact: 1 lb / 16
    "lb": 0.45359237,       # exact: 1 avoirdupois pound
}

TEMPERATURE_UNITS = {"C", "F", "K"}

# Category lookup: unit token -> category name. Length/weight tokens are
# lowercase; temperature tokens are uppercase single letters.
_CATEGORY_OF = {}
for _u in LENGTH_UNITS:
    _CATEGORY_OF[_u] = "length"
for _u in WEIGHT_UNITS:
    _CATEGORY_OF[_u] = "weight"
for _u in TEMPERATURE_UNITS:
    _CATEGORY_OF[_u] = "temperature"


class ConversionError(ValueError):
    """Raised for unknown units or cross-category conversion requests."""


def _normalize_unit(unit: str) -> str:
    """Normalize a user-supplied unit token to its canonical spelling.

    Temperature units are matched case-insensitively and returned uppercase
    (C/F/K). Length and weight units are matched case-insensitively and
    returned lowercase. Unknown tokens are returned stripped/lowercased so the
    caller can raise a precise 'unknown unit' error.
    """
    token = unit.strip()
    if token.upper() in TEMPERATURE_UNITS:
        return token.upper()
    return token.lower()


def category_of(unit: str) -> str:
    """Return the category ('length'|'weight'|'temperature') for a unit.

    Raises ConversionError if the unit is not recognised in any category.
    """
    canonical = _normalize_unit(unit)
    if canonical not in _CATEGORY_OF:
        known = ", ".join(sorted(LENGTH_UNITS)
                          + sorted(WEIGHT_UNITS)
                          + sorted(TEMPERATURE_UNITS))
        raise ConversionError(
            f"unknown unit '{unit}'. Known units are: {known}."
        )
    return _CATEGORY_OF[canonical]


def _convert_temperature(value: float, from_unit: str, to_unit: str) -> float:
    """Convert a temperature using affine formulas (offset-aware).

    Strategy: convert the input to Kelvin (the absolute anchor), then convert
    Kelvin to the requested output unit. This keeps every pairwise conversion
    correct without enumerating all six directed pairs.
    """
    # Step 1: input unit -> Kelvin
    if from_unit == "C":
        kelvin = value + 273.15
    elif from_unit == "F":
        kelvin = (value - 32.0) * 5.0 / 9.0 + 273.15
    else:  # from_unit == "K"
        kelvin = value

    # Step 2: Kelvin -> output unit
    if to_unit == "C":
        return kelvin - 273.15
    if to_unit == "F":
        return (kelvin - 273.15) * 9.0 / 5.0 + 32.0
    return kelvin  # to_unit == "K"


def convert(value: float, from_unit: str, to_unit: str) -> float:
    """Convert ``value`` from ``from_unit`` to ``to_unit``.

    Length and weight use exact ratio tables; temperature uses affine
    formulas. Raises ConversionError for unknown units or for a cross-category
    request (e.g. length -> weight), which is physically meaningless.
    """
    from_cat = category_of(from_unit)
    to_cat = category_of(to_unit)
    if from_cat != to_cat:
        raise ConversionError(
            f"cannot convert across categories: "
            f"'{from_unit}' is {from_cat} but '{to_unit}' is {to_cat}."
        )

    from_c = _normalize_unit(from_unit)
    to_c = _normalize_unit(to_unit)

    if from_cat == "temperature":
        return _convert_temperature(value, from_c, to_c)

    table = LENGTH_UNITS if from_cat == "length" else WEIGHT_UNITS
    # ratio conversion via the base unit (metre / kilogram)
    return value * table[from_c] / table[to_c]


def build_parser() -> argparse.ArgumentParser:
    """Construct the argparse command-line parser."""
    parser = argparse.ArgumentParser(
        prog="unit_converter",
        description=(
            "Offline, deterministic unit converter for length, weight and "
            "temperature. Length/weight are exact ratio conversions; "
            "temperature uses affine (offset) formulas."
        ),
        epilog=(
            "Examples:\n"
            "  unit_converter 100 cm m        -> 1.0\n"
            "  unit_converter 5 kg lb         -> 11.023113109243878\n"
            "  unit_converter 100 C F         -> 212.0\n"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("value", type=float, help="numeric value to convert")
    parser.add_argument("from_unit", help="source unit (e.g. m, kg, C)")
    parser.add_argument("to_unit", help="target unit (e.g. km, lb, F)")
    parser.add_argument(
        "-p", "--precision", type=int, default=None,
        help="round the result to this many decimal places (default: full precision)",
    )
    return parser


def format_result(result: float, precision: int | None) -> str:
    """Format a numeric result, optionally rounded to ``precision`` places."""
    if precision is not None:
        return f"{round(result, precision)}"
    return f"{result}"


def main(argv: list[str] | None = None) -> int:
    """CLI entry point. Returns a process exit code.

    Exit codes follow the conventional CLI split (sysexits-style):

      * 0 - success
      * 1 - a valid command line whose conversion was refused
            (unknown unit or cross-category request -> ConversionError)
      * 2 - a malformed command line, emitted by argparse itself
            (missing/extra arguments, non-numeric value, bad flags)

    Returning 1 (not 2) for ConversionError keeps the tool's own
    application errors distinct from argparse's usage errors, so callers
    and shell scripts can tell 'bad invocation' (2) apart from 'valid
    invocation, conversion refused' (1).
    """
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        result = convert(args.value, args.from_unit, args.to_unit)
    except ConversionError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    print(format_result(result, args.precision))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
