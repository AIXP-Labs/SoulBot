# unit_converter

An offline, deterministic command-line unit converter written in pure Python
(standard library only). It converts values across three physical-quantity
categories:

- **Length** - `mm`, `cm`, `m`, `km`, `in`, `ft`, `yd`, `mi`
- **Weight / mass** - `mg`, `g`, `kg`, `t`, `oz`, `lb`
- **Temperature** - `C`, `F`, `K`

There is no network access and no external service: the same inputs always
produce the same outputs.

## Installation

No installation and no dependencies are required beyond Python 3.8+. Clone or
copy the `unit_converter/` folder and run the script directly.

```
python unit_converter.py <value> <from_unit> <to_unit> [-p PRECISION]
```

## Usage

The tool takes a numeric value, a source unit, and a target unit, and prints
the converted value:

```
$ python unit_converter.py 100 cm m
1.0

$ python unit_converter.py 5 kg lb
11.023113109243878

$ python unit_converter.py 100 C F
212.0
```

Use `-p` / `--precision` to round the result to a fixed number of decimal
places:

```
$ python unit_converter.py 1 mi km -p 3
1.609
```

For negative values, use the `--` separator so the value is not parsed as an
option flag:

```
$ python unit_converter.py -- -40 C F
-40.0
```

### Length examples

```
$ python unit_converter.py 1 in mm
25.4

$ python unit_converter.py 1 ft in
12.0
```

### Weight examples

```
$ python unit_converter.py 1 lb kg
0.45359237

$ python unit_converter.py 1 oz g
28.349523125
```

### Temperature examples

```
$ python unit_converter.py 0 C K
273.15

$ python unit_converter.py 32 F K
273.15
```

## How conversions work

**Length and weight are ratio quantities.** Every unit is defined as an exact
number of base units (metres for length, kilograms for weight), so a
conversion is a simple ratio:

```
result = value * factor[from_unit] / factor[to_unit]
```

The anchor factors use the exact 1959 international definitions: `1 in = 25.4
mm` and `1 lb = 0.45359237 kg`.

**Temperature is an affine quantity, not a ratio.** Celsius and Fahrenheit
have non-zero offsets, so temperature is converted with affine formulas
(never a naive multiplication):

```
C -> F : F = C * 9/5 + 32
C -> K : K = C + 273.15
F -> K : K = (F - 32) * 5/9 + 273.15
```

Internally the tool converts any temperature to Kelvin first and then to the
requested output unit.

## Errors

The tool rejects two kinds of invalid *conversion* requests with a clear
message on `stderr` and exit code `1`:

- **Unknown unit** - a unit token not in any category:

  ```
  $ python unit_converter.py 1 furlong m
  error: unknown unit 'furlong'. Known units are: ...
  ```

- **Cross-category conversion** - converting between two different categories
  is physically meaningless and is refused:

  ```
  $ python unit_converter.py 1 m kg
  error: cannot convert across categories: 'm' is length but 'kg' is weight.
  ```

A **malformed command line** (missing/extra arguments, a non-numeric value, or
an unknown flag) is caught by `argparse` itself, which prints a usage message
to `stderr` and exits with code `2`. Keeping the two exit codes distinct lets
callers and shell scripts tell a *bad invocation* (`2`) apart from a *valid
invocation whose conversion was refused* (`1`).

Exit codes at a glance:

| Code | Meaning |
| ---- | ------- |
| `0`  | successful conversion |
| `1`  | valid command line, conversion refused (unknown unit / cross-category) |
| `2`  | malformed command line (argparse usage error) |

## Tests

Automated tests use the standard-library `unittest` module (no third-party
test runner required). They cover two layers:

- **Conversion layer** - the `convert()` / `category_of()` functions across all
  three categories, the exact inch/pound definitions, and the temperature
  affine edge cases (`0 C = 32 F = 273.15 K` and `-40 C = -40 F`).
- **CLI layer** - the `main(argv)` entry point's three documented process exit
  codes, driven in-process (no subprocess) via `io.StringIO` +
  `contextlib.redirect_stdout` / `redirect_stderr`: `0` for a successful
  conversion (including the `-p`/`--precision` variant), `1` for a refused
  conversion (unknown unit / cross-category, with an `error:` message on
  `stderr` and nothing on `stdout`), and `2` for a malformed command line -
  both a missing argument and a non-numeric value (argparse raises
  `SystemExit`, with a `usage` message on `stderr`).

The suite has 31 tests in total (25 conversion-layer + 6 CLI exit-code tests):

```
$ python -m unittest test_unit_converter -v
```

## Programmatic use

The conversion logic is also importable:

```python
from unit_converter import convert, category_of, ConversionError

convert(100, "cm", "m")   # -> 1.0
category_of("lb")          # -> "weight"
```
