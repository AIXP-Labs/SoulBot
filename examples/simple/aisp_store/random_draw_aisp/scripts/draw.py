#!/usr/bin/env python3
"""draw.py — equal-probability random draw for the random_draw_aisp skill.

This is an `execute_only` script resource declared in aisp_contract.resources with
requires_tools: ["shell"]. It is invoked by the `draw` node via `sys.run`, not
injected in full into the model context (mode gating). It emits a JSON summary on
stdout. Zero third-party deps (stdlib only).

It generalizes coin_flip_aisp (fixed two sides) to a user-supplied list of N
equal-weight options, drawing one option per pick with equal probability
1/len(options).

Randomness (NN1 LOCAL CSPRNG — default path):
  - By DEFAULT (no --seed) uses `secrets.randbelow(len(options))` (a
    cryptographically-secure RNG), never the `random` module, and stamps
    rng="secrets".
  - When --seed is given (opt-in reproducibility), uses a deterministic
    `random.Random(seed)` and stamps rng="seeded". Both paths draw unbiased,
    equal-probability picks via rejection sampling (_randbelow_with_getrandbits);
    NEVER `getrandbits() % bound` or `hash(seed) % bound` naive modulo.

Draw modes (4-path RNG matrix):
  - seed=None, distinct=False -> WITH-replacement via secrets.randbelow
        (default; pick-generation is byte-identical to v1.0.0).
  - seed given, distinct=False -> WITH-replacement via random.Random(seed).randrange
        (reproducible, unbiased).
  - seed=None, distinct=True  -> WITHOUT-replacement via secrets.SystemRandom().sample
        (CSPRNG/os.urandom, unbiased sampling-without-replacement).
  - seed given, distinct=True -> WITHOUT-replacement via random.Random(seed).sample
        (reproducible AND unbiased).
  The output records `mode` ('with_replacement'|'without_replacement') and echoes
  `seed` (null on the default path).

Security boundary (NN2 NO NETWORK):
  - Writes stdout only. No file writes, no network, no subprocess. stdlib only.

Input guard (NN4):
  - --n must be an integer in 1..100.
  - --options is a comma- and/or newline-delimited list; after stripping it must
    contain >= 2 options, all non-empty, and all DISTINCT. Repeated --option args
    are also accepted and appended to the list.
  - With --distinct, --n must be <= the number of options (cannot draw n distinct
    picks from fewer than n options).
    Any violation prints a JSON error to stderr and exits with a nonzero code.

Disclaimer (NN3):
  - The stdout payload carries a `disclaimer` string marking the result as a
    random, not-serious, not-advice outcome, so the report node can assert it.
    Seeded results are reproducible but still not a basis for serious decisions.
"""
import argparse
import json
import random
import secrets
import sys

DISCLAIMER = (
    "本结果由随机抽取生成(默认密码学安全随机 secrets; 传入 --seed 时为可复现的确定性 "
    "random.Random(seed)), 无放回(--distinct)仍等概率无偏; 仅供娱乐/打破僵局, "
    "不作为医疗/法律/财务等严肃决策依据 (random result, not advice)."
)


def parse_options(options_str, extra_options):
    """Split a comma/newline-delimited string into a stripped option list, then
    append any repeated --option args. Empty fragments are dropped so trailing
    delimiters do not create phantom empty options."""
    parts = []
    if options_str:
        normalized = options_str.replace("\r\n", "\n").replace("\r", "\n")
        for chunk in normalized.replace("\n", ",").split(","):
            stripped = chunk.strip()
            if stripped:
                parts.append(stripped)
    for opt in extra_options or []:
        stripped = opt.strip()
        if stripped:
            parts.append(stripped)
    return parts


def draw(n, options, seed=None, distinct=False):
    """Draw n options from `options`, equal probability 1/len(options) per option.

    4-path RNG matrix (all unbiased — rejection sampling via _randbelow, NEVER
    getrandbits%bound / hash(seed)%bound):
      - seed is None, distinct False -> with-replacement, secrets.randbelow (default;
            pick logic byte-identical to v1.0.0), rng='secrets'.
      - seed given,   distinct False -> with-replacement, random.Random(seed).randrange
            (reproducible), rng='seeded'.
      - seed is None, distinct True  -> without-replacement, secrets.SystemRandom().sample
            (CSPRNG), rng='secrets'.
      - seed given,   distinct True  -> without-replacement, random.Random(seed).sample
            (reproducible), rng='seeded'.
    """
    bound = len(options)
    if seed is None:
        rng = "secrets"
        if distinct:
            picks = secrets.SystemRandom().sample(options, n)
        else:
            picks = [options[secrets.randbelow(bound)] for _ in range(n)]
    else:
        rng = "seeded"
        rnd = random.Random(seed)
        if distinct:
            picks = rnd.sample(options, n)
        else:
            picks = [options[rnd.randrange(bound)] for _ in range(n)]
    mode = "without_replacement" if distinct else "with_replacement"
    counts = {opt: picks.count(opt) for opt in options}
    return {
        "rng": rng,
        "seed": seed,
        "mode": mode,
        "n": n,
        "options": options,
        "picks": picks,
        "counts": counts,
        "disclaimer": DISCLAIMER,
    }


def fail(message):
    json.dump({"error": message}, sys.stderr, ensure_ascii=False)
    sys.stderr.write("\n")
    return 2


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Equal-probability random draw from N options using a local CSPRNG (secrets) by default, or a reproducible seed (--seed); with or without replacement (--distinct)."
    )
    parser.add_argument("--n", type=int, default=1, help="Number of draws (1..100).")
    parser.add_argument(
        "--options",
        type=str,
        default="",
        help="Comma- and/or newline-delimited option list, e.g. \"苹果,香蕉,橙子\".",
    )
    parser.add_argument(
        "--option",
        action="append",
        default=[],
        dest="option",
        help="Repeatable single option; appended to the list from --options.",
    )
    parser.add_argument(
        "--seed",
        type=int,
        default=None,
        help="Optional integer seed for a REPRODUCIBLE deterministic draw (random.Random). "
        "Omit for a cryptographically-secure secrets draw. Same seed + same inputs -> same picks.",
    )
    parser.add_argument(
        "--distinct",
        action="store_true",
        default=False,
        help="Draw n DISTINCT options WITHOUT replacement (no repeats). "
        "Requires n <= number of options.",
    )
    args = parser.parse_args(argv)

    n = args.n
    options = parse_options(args.options, args.option)

    if not isinstance(n, int) or n < 1 or n > 100:
        return fail("n must be an integer in 1..100")
    if len(options) < 2:
        return fail("options must contain at least 2 non-empty entries")
    if not all(o for o in options):
        return fail("every option must be non-empty")
    if len(set(options)) != len(options):
        return fail("all options must be distinct")
    if args.distinct and n > len(options):
        return fail(
            "with --distinct, n must be <= number of options (cannot draw n distinct picks)"
        )

    json.dump(draw(n, options, seed=args.seed, distinct=args.distinct), sys.stdout, ensure_ascii=False)
    sys.stdout.write("\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
