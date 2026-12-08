import gzip
import importlib.util
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from mip_to_cp.mip_baseline import solve_mip


CHOICE = """NAME choice
OBJSENSE
 MAX
ROWS
 N profit
 L choose
COLUMNS
 choose_A profit 2 choose 1
 choose_B profit 3 choose 1
RHS
 rhs choose 1
BOUNDS
 BV bounds choose_A
 BV bounds choose_B
ENDATA
"""


class NativeMipBaselineTest(unittest.TestCase):
    def test_optional_dependency(self):
        with patch.dict(sys.modules, {"highspy": None}):
            result = solve_mip(Path("unused.mps"), Path("."), seconds=1, workers=1)
        self.assertEqual(result["status"], "UNAVAILABLE")
        self.assertIsNone(result["values"])
        json.dumps(result, allow_nan=False)

    @unittest.skipUnless(importlib.util.find_spec("highspy"), "requires optional highspy")
    def test_original_names_maximization_gzip_and_multiple_worker_counts(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            plain = directory / "choice.mps"
            plain.write_text(CHOICE, encoding="ascii")
            compressed = directory / "choice.mps.gz"
            compressed.write_bytes(gzip.compress(plain.read_bytes()))
            for path, workers in ((plain, 1), (compressed, 2)):
                with self.subTest(path=path):
                    result = solve_mip(path, directory, seconds=5, workers=workers)
                    self.assertEqual(result["status"], "OPTIMAL", result)
                    self.assertEqual(result["values"], {"choose_A": 0.0, "choose_B": 1.0})
                    self.assertEqual(result["objective"], 3.0)
                    self.assertEqual(result["bound"], 3.0)
                    json.dumps(result, allow_nan=False)

    @unittest.skipUnless(importlib.util.find_spec("highspy"), "requires optional highspy")
    def test_infeasible_has_no_incumbent(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            path = directory / "infeasible.mps"
            path.write_text(CHOICE.replace("rhs choose 1", "rhs choose -1"), encoding="ascii")
            result = solve_mip(path, directory, seconds=5, workers=1)
            self.assertEqual(result["status"], "INFEASIBLE", result)
            self.assertIsNone(result["values"])
            self.assertIsNone(result["objective"])
            json.dumps(result, allow_nan=False)

    @unittest.skipUnless(importlib.util.find_spec("highspy"), "requires optional highspy")
    def test_lp_optimal_bound_uses_lp_objective(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            path = directory / "continuous.mps"
            path.write_text(CHOICE.replace(" BV bounds", " UP bounds").replace(
                "bounds choose_A\n", "bounds choose_A 1\n").replace(
                "bounds choose_B\n", "bounds choose_B 1\n"), encoding="ascii")
            result = solve_mip(path, directory, seconds=5, workers=1)
            self.assertEqual(result["status"], "OPTIMAL", result)
            self.assertEqual(result["bound"], 3.0)


if __name__ == "__main__":
    unittest.main()
