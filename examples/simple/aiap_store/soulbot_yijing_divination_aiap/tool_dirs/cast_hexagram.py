#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
cast_hexagram.py — 易经三枚铜钱法起卦数字生成器 (Yijing three-coin caster)

PURPOSE
    Generate the six line values (初爻 -> 上爻) for a Yijing (I-Ching) hexagram
    using the traditional three-coin method (三枚铜钱法). Six casts; each cast
    tosses three coins. Each coin is secrets.choice([2, 3]) where 3 = 正面/阳
    (heads/yang) and 2 = 反面/阴 (tails/yin). The sum of the three coins is the
    line value 6/7/8/9. This naturally reproduces the traditional probability
    distribution P(6)=1/8, P(7)=3/8, P(8)=3/8, P(9)=1/8.

    Line value mapping:
        6 = 老阴 (old yin)   -> yin, changing (变爻)
        7 = 少阳 (young yang)-> yang, static
        8 = 少阴 (young yin) -> yin, static
        9 = 老阳 (old yang)  -> yang, changing (变爻)
    A line is a changing line (变爻) iff its value is in {6, 9}.

INTERFACE
    Reads no input files. Writes no files. Performs no network access.
    Outputs a single JSON object to stdout. In addition to the raw line values,
    the tool deterministically identifies the primary, changed, mutual,
    reversed and inverted hexagrams from a complete King Wen lookup table.
    Hexagram identification is never delegated to the language model.

    Core output:
        {
            "lines":          [6 ints, 初爻 -> 上爻],
            "yin_yang":       [6 strings "阳"/"阴", 初爻 -> 上爻],
            "changing_lines": [positions 1..6 of changing lines],
            "coins_detail":   [[3 coin values] per cast, 初爻 -> 上爻],
            "method":         "three_coins",
            "rng":            "secrets_csprng"   (or "seeded_prng" when --seed given)
        }

SECURITY CONSTRAINTS
    - Pure standard library only: secrets, json, argparse, sys (+ random for --seed).
    - secrets = cryptographically secure CSPRNG (default randomness source).
    - READ-ONLY: emits numbers to stdout only. Zero file writes, zero network,
      no access to yijing_history or any other program data.
    - exit 0 on success; exit non-zero only on argument/internal error.

EXIT CODES AND DIAGNOSTICS (C-adv-3, v1.22.0)
    0  success — a complete JSON object was written to stdout.
    2  usage error — bad or contradictory arguments, or six lines that are not
       all 0/1 and not all 6/7/8/9. Argparse owns this code.
    3  internal error — anything else. Emitted deliberately instead of letting a
       bare traceback escape, so the caller can tell "the tool refused the input"
       (2) apart from "the tool broke" (3).

    Every non-zero exit writes ONE machine-readable diagnostic line to stderr and
    nothing to stdout:

        cast_hexagram: {"error": {"code": <int>, "kind": "<usage|internal>",
                        "message": "<text>", "exception": "<ClassName|null>"}}

    Why this matters: the AISOP consumer (CastHexagram) already declares a
    degrade-to-LLM-simulation fallback on a non-zero exit. Before v1.22.0 an
    internal fault escaped as an unstructured traceback, so that documented
    fallback path could not be triggered deliberately or tested. stdout stays
    strictly reserved for the result object — diagnostics never contaminate it,
    because the caller parses stdout as JSON.

OPTIONS
    --seed INT   Reproducible casting for SimulateStep tests only. Uses
                 random.Random(seed) instead of secrets. Default: no seed
                 -> secrets true randomness. NOT for production divination.
    --pretty     Pretty-print the JSON (2-space indent) instead of compact.
    --lines N... Identify six supplied static or changing lines instead of
                 casting. Values must be all 0/1 or all 6/7/8/9, ordered
                 from the bottom line to the top line.
"""

import argparse
import json
import secrets
import sys

# Exit codes (C-adv-3, v1.22.0). See EXIT CODES AND DIAGNOSTICS in the module docstring.
EXIT_OK = 0
EXIT_USAGE = 2       # argparse's own convention; kept identical so callers see one usage code
EXIT_INTERNAL = 3


def _diagnose(message, code, exception=None):
    """Write one machine-readable diagnostic line to stderr and return the exit code.

    stdout is never touched here: the caller parses stdout as JSON, so a diagnostic
    on stdout would corrupt a successful-looking parse. Failure to write the
    diagnostic (closed stderr, encoding fault) must not mask the original error, so
    it is swallowed and the exit code is still returned.
    """
    payload = {
        "error": {
            "code": code,
            "kind": "usage" if code == EXIT_USAGE else "internal",
            "message": str(message),
            "exception": type(exception).__name__ if exception is not None else None,
        }
    }
    try:
        sys.stderr.write("cast_hexagram: " + json.dumps(payload, ensure_ascii=False) + "\n")
        sys.stderr.flush()
    except Exception:  # noqa: BLE001 - a broken stderr must not hide the real failure
        pass
    return code


# Coin faces: 3 = 正面/阳 (heads/yang), 2 = 反面/阴 (tails/yin)
COIN_FACES = [2, 3]

# Line value -> (阴阳, is_changing). 变爻 = value in {6, 9}.
LINE_MAP = {
    6: ("阴", True),   # 老阴 old yin (changing)
    7: ("阳", False),  # 少阳 young yang (static)
    8: ("阴", False),  # 少阴 young yin (static)
    9: ("阳", True),   # 老阳 old yang (changing)
}

# Bit order is always bottom-to-top. This is the point that distinguishes
# 震/艮 and 巽/兑 and must not be inferred from a drawn top-to-bottom glyph.
TRIGRAMS = {
    (1, 1, 1): {"name": "乾", "symbol": "☰", "element": "天"},
    (1, 1, 0): {"name": "兑", "symbol": "☱", "element": "泽"},
    (1, 0, 1): {"name": "离", "symbol": "☲", "element": "火"},
    (1, 0, 0): {"name": "震", "symbol": "☳", "element": "雷"},
    (0, 1, 1): {"name": "巽", "symbol": "☴", "element": "风"},
    (0, 1, 0): {"name": "坎", "symbol": "☵", "element": "水"},
    (0, 0, 1): {"name": "艮", "symbol": "☶", "element": "山"},
    (0, 0, 0): {"name": "坤", "symbol": "☷", "element": "地"},
}

# King Wen order: (Chinese name, upper trigram, lower trigram).
HEXAGRAM_SPECS = (
    ("乾为天", "乾", "乾"), ("坤为地", "坤", "坤"),
    ("水雷屯", "坎", "震"), ("山水蒙", "艮", "坎"),
    ("水天需", "坎", "乾"), ("天水讼", "乾", "坎"),
    ("地水师", "坤", "坎"), ("水地比", "坎", "坤"),
    ("风天小畜", "巽", "乾"), ("天泽履", "乾", "兑"),
    ("地天泰", "坤", "乾"), ("天地否", "乾", "坤"),
    ("天火同人", "乾", "离"), ("火天大有", "离", "乾"),
    ("地山谦", "坤", "艮"), ("雷地豫", "震", "坤"),
    ("泽雷随", "兑", "震"), ("山风蛊", "艮", "巽"),
    ("地泽临", "坤", "兑"), ("风地观", "巽", "坤"),
    ("火雷噬嗑", "离", "震"), ("山火贲", "艮", "离"),
    ("山地剥", "艮", "坤"), ("地雷复", "坤", "震"),
    ("天雷无妄", "乾", "震"), ("山天大畜", "艮", "乾"),
    ("山雷颐", "艮", "震"), ("泽风大过", "兑", "巽"),
    ("坎为水", "坎", "坎"), ("离为火", "离", "离"),
    ("泽山咸", "兑", "艮"), ("雷风恒", "震", "巽"),
    ("天山遁", "乾", "艮"), ("雷天大壮", "震", "乾"),
    ("火地晋", "离", "坤"), ("地火明夷", "坤", "离"),
    ("风火家人", "巽", "离"), ("火泽睽", "离", "兑"),
    ("水山蹇", "坎", "艮"), ("雷水解", "震", "坎"),
    ("山泽损", "艮", "兑"), ("风雷益", "巽", "震"),
    ("泽天夬", "兑", "乾"), ("天风姤", "乾", "巽"),
    ("泽地萃", "兑", "坤"), ("地风升", "坤", "巽"),
    ("泽水困", "兑", "坎"), ("水风井", "坎", "巽"),
    ("泽火革", "兑", "离"), ("火风鼎", "离", "巽"),
    ("震为雷", "震", "震"), ("艮为山", "艮", "艮"),
    ("风山渐", "巽", "艮"), ("雷泽归妹", "震", "兑"),
    ("雷火丰", "震", "离"), ("火山旅", "离", "艮"),
    ("巽为风", "巽", "巽"), ("兑为泽", "兑", "兑"),
    ("风水涣", "巽", "坎"), ("水泽节", "坎", "兑"),
    ("风泽中孚", "巽", "兑"), ("雷山小过", "震", "艮"),
    ("水火既济", "坎", "离"), ("火水未济", "离", "坎"),
)

HEXAGRAMS = {
    (upper, lower): {"number": number, "name": name, "symbol": chr(0x4DBF + number)}
    for number, (name, upper, lower) in enumerate(HEXAGRAM_SPECS, start=1)
}


def _normalize_lines(values):
    if len(values) != 6:
        raise ValueError("exactly six lines are required")
    if all(value in (0, 1) for value in values):
        return [7 if value else 8 for value in values]
    if all(value in LINE_MAP for value in values):
        return list(values)
    raise ValueError("lines must be all 0/1 or all 6/7/8/9")


def _identity(bits):
    lower_bits, upper_bits = tuple(bits[:3]), tuple(bits[3:])
    lower, upper = TRIGRAMS[lower_bits], TRIGRAMS[upper_bits]
    identity = dict(HEXAGRAMS[(upper["name"], lower["name"])])
    identity.update(
        {
            "upper_trigram": {**upper, "bits_bottom_to_top": "".join(map(str, upper_bits))},
            "lower_trigram": {**lower, "bits_bottom_to_top": "".join(map(str, lower_bits))},
            "lines_bottom_to_top": list(bits),
        }
    )
    return identity


def identify(lines):
    """Return deterministic identities for the five standard related hexagrams."""
    lines = _normalize_lines(lines)
    bits = [1 if value in (7, 9) else 0 for value in lines]
    changed = [1 - bit if value in (6, 9) else bit for bit, value in zip(bits, lines)]
    mutual = bits[1:4] + bits[2:5]
    return {
        "primary_hexagram": _identity(bits),
        "changed_hexagram": _identity(changed),
        "mutual_hexagram": _identity(mutual),
        "reverse_hexagram": _identity(list(reversed(bits))),
        "inverse_hexagram": _identity([1 - bit for bit in bits]),
    }


def _toss_three_coins(picker):
    """Toss three coins using the supplied picker callable.

    picker() must return one element of COIN_FACES. Returns (line_value, [coins]).
    line_value is the sum of three coins -> one of 6/7/8/9.
    """
    coins = [picker(COIN_FACES) for _ in range(3)]
    return sum(coins), coins


def cast(seed=None):
    """Cast a full hexagram (six lines, 初爻 -> 上爻).

    seed=None -> secrets CSPRNG (default, cryptographically secure true random).
    seed=int  -> random.Random(seed) deterministic sequence (reproducible test).
    """
    if seed is None:
        picker = secrets.choice
        rng_label = "secrets_csprng"
    else:
        import random  # local import: only when reproducible mode requested
        rng = random.Random(seed)
        picker = rng.choice
        rng_label = "seeded_prng"

    lines = []
    yin_yang = []
    changing_lines = []
    coins_detail = []

    # Six casts: cast 1 = 初爻 (bottom line) ... cast 6 = 上爻 (top line).
    for position in range(1, 7):
        value, coins = _toss_three_coins(picker)
        polarity, is_changing = LINE_MAP[value]
        lines.append(value)
        yin_yang.append(polarity)
        coins_detail.append(coins)
        if is_changing:
            changing_lines.append(position)

    result = {
        "lines": lines,
        "yin_yang": yin_yang,
        "changing_lines": changing_lines,
        "coins_detail": coins_detail,
        "method": "three_coins",
        "rng": rng_label,
    }
    result.update(identify(lines))
    return result


def from_lines(values):
    """Build the same output contract from user-supplied bottom-to-top lines."""
    lines = _normalize_lines(values)
    result = {
        "lines": lines,
        "yin_yang": [LINE_MAP[value][0] for value in lines],
        "changing_lines": [i for i, value in enumerate(lines, start=1) if value in (6, 9)],
        "coins_detail": [],
        "method": "provided_lines",
        "rng": "not_applicable",
    }
    result.update(identify(lines))
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Yijing three-coin hexagram caster (secrets CSPRNG true random)."
    )
    parser.add_argument(
        "--seed",
        type=int,
        default=None,
        help="Reproducible PRNG seed for SimulateStep tests only; default uses secrets true randomness.",
    )
    parser.add_argument(
        "--pretty",
        action="store_true",
        help="Pretty-print JSON output with 2-space indentation.",
    )
    parser.add_argument(
        "--lines",
        nargs=6,
        type=int,
        metavar=("L1", "L2", "L3", "L4", "L5", "L6"),
        help="Six bottom-to-top lines, all 0/1 or all 6/7/8/9; bypass casting.",
    )
    args = parser.parse_args(argv)

    # --- usage errors: reported through the diagnostic channel, exit 2.
    if args.lines is not None and args.seed is not None:
        return _diagnose("--seed and --lines are mutually exclusive", EXIT_USAGE)
    try:
        result = from_lines(args.lines) if args.lines is not None else cast(seed=args.seed)
    except ValueError as exc:
        return _diagnose(exc, EXIT_USAGE, exc)
    except Exception as exc:  # noqa: BLE001 - deliberate: classify, do not leak a traceback
        return _diagnose("hexagram derivation failed: %s" % exc, EXIT_INTERNAL, exc)

    # --- serialisation and emission: a fault here is internal, not the user's fault.
    try:
        encoded = json.dumps(result, ensure_ascii=False, indent=2 if args.pretty else None)
    except Exception as exc:  # noqa: BLE001
        return _diagnose("result is not JSON-serialisable: %s" % exc, EXIT_INTERNAL, exc)

    try:
        sys.stdout.write(encoded)
        sys.stdout.write("\n")
        sys.stdout.flush()
    except BrokenPipeError as exc:
        # The consumer closed the pipe. Nothing was wrong with the cast, but the
        # result did not arrive, so success must not be claimed.
        return _diagnose("stdout closed before the result was delivered", EXIT_INTERNAL, exc)
    except Exception as exc:  # noqa: BLE001
        return _diagnose("failed to write result to stdout: %s" % exc, EXIT_INTERNAL, exc)

    return EXIT_OK


if __name__ == "__main__":
    try:
        sys.exit(main())
    except SystemExit:
        raise
    except KeyboardInterrupt:
        sys.exit(_diagnose("interrupted", EXIT_INTERNAL))
    except Exception as exc:  # noqa: BLE001 - last resort: never let a bare traceback escape
        sys.exit(_diagnose("unhandled internal error: %s" % exc, EXIT_INTERNAL, exc))
