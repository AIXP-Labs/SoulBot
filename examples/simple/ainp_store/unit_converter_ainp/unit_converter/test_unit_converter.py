#!/usr/bin/env python3
"""Basic tests for unit_converter.

Pure standard-library ``unittest`` - no third-party dependencies. Covers all
three conversion categories plus the temperature affine edge cases that a
naive ratio implementation would get wrong.

Run with either::

    python -m unittest test_unit_converter
    python test_unit_converter.py
"""

import contextlib
import io
import unittest

from unit_converter import (
    ConversionError,
    category_of,
    convert,
    main,
)


class LengthConversionTests(unittest.TestCase):
    def test_metre_identity(self):
        self.assertEqual(convert(1.0, "m", "m"), 1.0)

    def test_cm_to_m(self):
        self.assertAlmostEqual(convert(100.0, "cm", "m"), 1.0)

    def test_m_to_km(self):
        self.assertAlmostEqual(convert(1500.0, "m", "km"), 1.5)

    def test_inch_is_exactly_25_4_mm(self):
        # 1959 international inch definition: 1 in = 25.4 mm exactly.
        self.assertAlmostEqual(convert(1.0, "in", "mm"), 25.4)

    def test_mile_to_metres(self):
        self.assertAlmostEqual(convert(1.0, "mi", "m"), 1609.344)

    def test_foot_to_inch(self):
        self.assertAlmostEqual(convert(1.0, "ft", "in"), 12.0)


class WeightConversionTests(unittest.TestCase):
    def test_kg_identity(self):
        self.assertEqual(convert(1.0, "kg", "kg"), 1.0)

    def test_g_to_kg(self):
        self.assertAlmostEqual(convert(2500.0, "g", "kg"), 2.5)

    def test_pound_is_exactly_0_45359237_kg(self):
        # 1959 avoirdupois pound definition: 1 lb = 0.45359237 kg exactly.
        self.assertAlmostEqual(convert(1.0, "lb", "kg"), 0.45359237)

    def test_ounce_to_gram(self):
        # 1 oz = 1/16 lb = 28.349523125 g
        self.assertAlmostEqual(convert(1.0, "oz", "g"), 28.349523125)

    def test_kg_to_pound(self):
        self.assertAlmostEqual(convert(5.0, "kg", "lb"), 11.023113109243878)


class TemperatureConversionTests(unittest.TestCase):
    def test_water_freezing_point_c_to_f(self):
        self.assertAlmostEqual(convert(0.0, "C", "F"), 32.0)

    def test_water_freezing_point_c_to_k(self):
        # 0 C = 273.15 K exactly.
        self.assertAlmostEqual(convert(0.0, "C", "K"), 273.15)

    def test_water_boiling_point_c_to_f(self):
        self.assertAlmostEqual(convert(100.0, "C", "F"), 212.0)

    def test_minus_40_is_equal_in_c_and_f(self):
        # The famous affine crossover: -40 C = -40 F.
        self.assertAlmostEqual(convert(-40.0, "C", "F"), -40.0)

    def test_f_to_k_roundtrip(self):
        # 32 F -> 273.15 K
        self.assertAlmostEqual(convert(32.0, "F", "K"), 273.15)

    def test_k_to_c(self):
        self.assertAlmostEqual(convert(300.0, "K", "C"), 26.85)

    def test_affine_not_ratio(self):
        # A naive ratio implementation would give 0 C -> 0 F. Assert it does
        # not, proving the offset is applied.
        self.assertNotAlmostEqual(convert(0.0, "C", "F"), 0.0)


class ErrorHandlingTests(unittest.TestCase):
    def test_unknown_unit_raises(self):
        with self.assertRaises(ConversionError):
            convert(1.0, "furlong", "m")

    def test_cross_category_raises(self):
        # length -> weight is physically meaningless and must be rejected.
        with self.assertRaises(ConversionError):
            convert(1.0, "m", "kg")

    def test_cross_category_temperature_raises(self):
        with self.assertRaises(ConversionError):
            convert(1.0, "C", "m")

    def test_category_of_length(self):
        self.assertEqual(category_of("km"), "length")

    def test_category_of_weight(self):
        self.assertEqual(category_of("lb"), "weight")

    def test_category_of_temperature(self):
        self.assertEqual(category_of("F"), "temperature")

    def test_unit_case_insensitive(self):
        # Uppercase length/weight tokens still resolve.
        self.assertAlmostEqual(convert(100.0, "CM", "M"), 1.0)


class MainCliExitCodeTests(unittest.TestCase):
    """Cover the three main(argv) process exit codes at the CLI layer.

    The existing 25 tests exercise the convert()/category_of() function layer
    only. These tests drive the argparse-backed main() entry point in-process
    (stdlib io.StringIO + contextlib.redirect_stdout/redirect_stderr, no
    subprocess), asserting the documented exit-code contract:

      * 0 - successful conversion (result printed to stdout)
      * 1 - valid command line, conversion refused (ConversionError -> stderr)
      * 2 - malformed command line (argparse raises SystemExit)
    """

    def test_main_success_returns_0(self):
        # A valid conversion returns exit code 0 and prints the result.
        # F1: also capture stderr and assert it stays empty on the success
        # path, so a stray error print on the happy path would be caught.
        out = io.StringIO()
        err = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = main(["100", "cm", "m"])
        self.assertEqual(code, 0)
        # 100 cm == 1.0 m; format_result prints the plain float.
        self.assertEqual(out.getvalue().strip(), "1.0")
        self.assertEqual(err.getvalue(), "")

    def test_main_conversion_error_returns_1(self):
        # An unknown unit is a valid command line whose conversion is refused:
        # main() catches ConversionError, prints 'error: ...' to stderr, and
        # returns 1 (NOT argparse's usage-error code 2).
        out = io.StringIO()
        err = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = main(["1", "furlong", "m"])
        self.assertEqual(code, 1)
        stderr = err.getvalue()
        self.assertTrue(
            stderr.startswith("error:"),
            f"stderr should start with 'error:', got: {stderr!r}",
        )
        self.assertIn("unknown unit", stderr)
        # F2: nothing should be written to stdout on the refusal path.
        self.assertEqual(out.getvalue(), "")

    def test_main_cross_category_error_returns_1(self):
        # A cross-category request (length -> weight) is also a refused
        # conversion: exit code 1 with the 'cannot convert across categories'
        # message on stderr.
        out = io.StringIO()
        err = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = main(["1", "m", "kg"])
        self.assertEqual(code, 1)
        stderr = err.getvalue()
        # F5: supply an f-string diagnostic to match the sibling unknown-unit
        # test's symmetric failure message instead of a bare assertTrue.
        self.assertTrue(
            stderr.startswith("error:"),
            f"stderr should start with 'error:', got: {stderr!r}",
        )
        self.assertIn("cannot convert across categories", stderr)
        # F2: nothing should be written to stdout on the refusal path.
        self.assertEqual(out.getvalue(), "")

    def test_main_usage_error_exits_2(self):
        # A malformed command line (missing to_unit) is caught by argparse
        # itself, which prints a usage message to stderr and raises
        # SystemExit(2). main() never gets to return here.
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            with self.assertRaises(SystemExit) as ctx:
                main(["1", "m"])
        self.assertEqual(ctx.exception.code, 2)
        self.assertIn("usage", err.getvalue())

    def test_main_precision_flag_returns_0(self):
        # F3: the -p/--precision flag is an exit-code-0 CLI variant that was
        # previously untested. 1 mi == 1609.344 m == 1.609344 km, rounded to
        # 3 decimal places -> '1.609'.
        out = io.StringIO()
        err = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = main(["1", "mi", "km", "-p", "3"])
        self.assertEqual(code, 0)
        self.assertEqual(out.getvalue().strip(), "1.609")
        self.assertEqual(err.getvalue(), "")

    def test_main_nonnumeric_value_exits_2(self):
        # F4: a non-numeric value is rejected by argparse's type=float BEFORE
        # main() ever calls convert(), so it is a DISTINCT exit-2 sub-path
        # from the missing-argument usage error: argparse prints a usage
        # message to stderr and raises SystemExit(2).
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            with self.assertRaises(SystemExit) as ctx:
                main(["abc", "cm", "m"])
        self.assertEqual(ctx.exception.code, 2)
        self.assertIn("usage", err.getvalue())


if __name__ == "__main__":
    unittest.main()
