import gzip
import itertools
import tempfile
import unittest
from fractions import Fraction
from pathlib import Path

from mip_to_cp.mps import UnsupportedModel, read_mps


PROBLEM = """NAME MODEL
OBJSENSE
 MAX
ROWS
 N obj
 L limit
 E eq
 G demand
COLUMNS
 marker0 'MARKER' 'INTORG'
 y obj 1.250 limit -0.25
 y eq 1 demand 0.5
 x obj -3D-1 limit 0.50
 x eq 1 demand 0.5
 marker1 'MARKER' 'INTEND'
RHS
 base limit .25 eq 1
 base demand 0.5 obj -0.75
RANGES
 rng eq 1
BOUNDS
 LI b y 0
 UI b y 2
 BV b x
ENDATA
"""


class MpsTests(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.out = Path(work.name)

    def read(self, content, compressed=False):
        name = self.out / ("in.mps.gz" if compressed else "in.mps")
        if compressed:
            name.write_bytes(gzip.compress(content.encode()))
        else:
            name.write_text(content)
        return read_mps(name)

    def test_scaled_rows_and_original_fraction_verification(self):
        model = self.read(PROBLEM, True)
        self.assertEqual(model.names, ["y", "x"])
        self.assertEqual(model.sense, "max")
        self.assertEqual(model.bounds, [(0, 2), (0, 1)])
        self.assertEqual(model.objective_scale, 20)
        self.assertEqual(model.verify([1, 1]), Fraction(17, 10))
        # Check every assignment against the three independently written source constraints.
        for y, x in itertools.product(range(3), range(2)):
            if -y + 2 * x <= 1 and 1 <= y + x <= 2 and y + x >= 1:
                self.assertEqual(model.verify([y, x]), (25 * y - 6 * x + 15) / Fraction(20))
            else:
                with self.assertRaises(ValueError):
                    model.verify([y, x])
        for bad in ([1], [1.0, 0], [True, 0], [3, 0]):
            with self.assertRaises(ValueError):
                model.verify(bad)
        model.write_linear(self.out)
        model_text = (self.out / "model.mzn").read_text()
        self.assertIn("solve maximize objective", model_text)
        self.assertIn("cost = [25, -6];", (self.out / "instance.dzn").read_text())
        self.assertIn("offset = 15;", (self.out / "instance.dzn").read_text())
        self.assertEqual(model.describe()["n_nonzeros"], 6)

    def test_family_summary_chooses_nonempty_rows_and_scaled_samples(self):
        source = PROBLEM.replace(" L limit", " L room(1)\n L limit").replace("limit", "room(2)")
        summary = self.read(source).describe()
        group = summary["row_families"][0]
        self.assertEqual((group["prefix"], group["count"], group["nonempty_count"]), ("room", 2, 1))
        first = summary["row_examples"][0]
        self.assertEqual((first["index"], first["name"], first["coefficients"]), (2, "room(2)", [-1, 2]))
        self.assertEqual(first["column_names"], ["y", "x"])
        self.assertEqual([e["cost"] for e in summary["objective_examples"]], [25, -6])
        self.assertEqual(summary["objective_offset"], 15)

    def test_missing_bounds_on_integer_markers_are_binary(self):
        text = PROBLEM.split("BOUNDS")[0] + "ENDATA\n"
        model = self.read(text.replace("OBJSENSE\n MAX\n", ""))
        self.assertEqual(model.bounds, [(0, 1), (0, 1)])
        self.assertEqual(model.sense, "min")

    def test_named_and_unnamed_rhs_bounds(self):
        text = PROBLEM.replace(" base ", " ").replace(" rng ", " ").replace(" b ", " ")
        self.assertEqual(self.read(text).verify([1, 0]), Fraction(2))
        text = text.replace(" marker0 'MARKER' 'INTORG'\n", "").replace(" marker1 'MARKER' 'INTEND'\n", "")
        self.assertEqual(self.read(text).verify([1, 0]), Fraction(2))

    def test_ranges_for_all_three_row_senses(self):
        model = self.read(PROBLEM.replace("rng eq 1", "rng eq -1 limit -2\n rng demand -2"))
        self.assertEqual([(r.lower, r.upper) for r in model.rows],
                         [(Fraction(-7, 4), Fraction(1, 4)), (0, 1), (Fraction(1, 2), Fraction(5, 2))])

    def test_integer_bound_rounding_and_marker_continuation(self):
        text = PROBLEM.replace(" LI b y 0", " LI b y -1.2").replace(" UI b y 2", " UI b y 2.9")
        text = text.replace(" y eq 1 demand 0.5", "              eq 1 demand 0.5")
        self.assertEqual(self.read(text).bounds[0], (-1, 2))

    def test_out_of_scope_is_explicit(self):
        cases = [
            PROBLEM.replace(" marker0 'MARKER' 'INTORG'\n", "").replace(
                " marker1 'MARKER' 'INTEND'\n", "").replace(" LI b y 0\n UI b y 2", " UP b y 2"),
            PROBLEM.replace(" UI b y 2\n", ""),
            PROBLEM.replace(" UI b y 2", " UI b y 10000000000000000"),
            PROBLEM.replace(" x eq 1 demand", " x eq 10000000000000000 demand"),
            PROBLEM.replace(" BV b x", " SC b x 2"),
            PROBLEM.replace(" marker1 'MARKER' 'INTEND'\n", ""),
            PROBLEM.replace("ENDATA", "SOS\n S1 sos\nENDATA"),
            PROBLEM.replace(" base demand", " other demand"),
            PROBLEM.replace(" N obj", " N other\n N obj"),
            PROBLEM.replace(" x eq 1", " x obj 1"),
            PROBLEM.replace("ENDATA", ""),
            PROBLEM + "BOUNDS\n",
        ]
        for text in cases:
            with self.subTest(text=text):
                with self.assertRaises(UnsupportedModel):
                    self.read(text)

    def test_missing_bounds_from_signed_ranged_singletons(self):
        # -7 <= -2 x <= -2.5 and 0.5 <= 0.25 y <= 1.1.
        text = """NAME derived
ROWS
 N obj
 L nx
 G py
COLUMNS
 mark0 'MARKER' 'INTORG'
 x nx -2 obj 10
 y py 0.25 obj 2
 mark1 'MARKER' 'INTEND'
RHS
 b nx -2.5 py .5
RANGES
 b nx -4.5 py -0.6
BOUNDS
 FR b x
 FR b y
ENDATA
"""
        m = self.read(text)
        self.assertEqual(m.bounds, [(2, 3), (2, 4)])
        self.assertEqual(m.describe()["derived_bound_count"], 4)
        self.assertEqual(m.verify([3, 4]), 38)
        # A negative coefficient in a one-sided row gives only a lower bound.
        with self.assertRaisesRegex(UnsupportedModel, "unbounded variable domain for x"):
            self.read(text.replace("b nx -4.5 py -0.6", "b py -0.6"))

    def test_singleton_recovers_upper_from_equality(self):
        source = PROBLEM.replace(" UI b y 2\n", "").replace(" x eq 1 demand", " x eq 0 demand")
        model = self.read(source)
        self.assertEqual(model.bounds[0], (0, 2))
        self.assertEqual(model.derived_bound_count, 1)
        self.assertEqual(model.verify([2, 0]), Fraction(13, 4))

    def test_fixed_cards_with_spaces_in_names_are_not_split_into_fake_columns(self):
        def column(name, row, val):
            return f"    {name:<8}  {row:<8}  {val:>12}"
        # Blind splitting would read (x, eq=1, demand=1) instead of ("x eq 1", demand=1).
        text = PROBLEM.replace(" x eq 1 demand 0.5", column("x eq 1", "demand", "1"))
        with self.assertRaisesRegex(UnsupportedModel, "embedded spaces"):
            self.read(text)
        text = PROBLEM.replace(" x obj -3D-1 limit 0.50", column("x", "obj", "-3D-1"))
        text = text.replace(" x eq 1 demand 0.5", column(" x", "eq", "1"))
        with self.assertRaisesRegex(UnsupportedModel, "padding"):
            self.read(text)
        text = PROBLEM.replace(" BV b x", " BV           " + "b x".ljust(8))
        with self.assertRaisesRegex(UnsupportedModel, "embedded spaces"):
            self.read(text)
        text = PROBLEM.replace(" L limit", " L  row name")
        with self.assertRaisesRegex(UnsupportedModel, "embedded spaces"):
            self.read(text)

    def test_signed_offset_and_zero_nonzeros(self):
        tiny = """NAME empty
*SENSE:Minimize
ROWS
 N obj
 E empty
COLUMNS
 x obj 0
RHS
 rhs obj 2
BOUNDS
 BV b x
ENDATA
"""
        m = self.read(tiny)
        self.assertEqual(m.verify([0]), -2)
        self.assertEqual(m.describe()["n_nonzeros"], 0)
        self.assertEqual(m.objective_scale, 1)
