import gzip
import os
import shutil
import subprocess
import tempfile
import unittest
from fractions import Fraction
from pathlib import Path
from unittest.mock import patch

from mip_to_cp.checker import check_original, write_miplib_solution


MPS = """NAME          SIMPLE
ROWS
 N  COST
 E  ONE
COLUMNS
    X         COST      1.125          ONE       1
    Y         COST      2              ONE       1
RHS
    RHS1      ONE       1
BOUNDS
 BV BND1      X
 BV BND1      Y
ENDATA
"""


class CheckerTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.work = Path(temp.name)
        self.sol = self.work / "candidate.sol"

    def test_exact_number_output_and_atomic_rejection(self):
        write_miplib_solution(self.sol, ["X", "Y"], [2**60 + 1, Fraction(-1, 8)], Fraction(1, 3))
        lines = self.sol.read_text().splitlines()
        self.assertLess(abs(Fraction(lines[0].split()[1]) - Fraction(1, 3)), Fraction(1, 10**25))
        self.assertEqual(lines[1:], [f"X {2**60 + 1}", "Y -0.125"])
        for names, values in [(["X"], [Fraction(1, 3)]), (["X"], []),
                              (["X", "X"], [1, 2]), (["a b"], [0])]:
            with self.subTest(names=names, values=values), self.assertRaises(ValueError):
                write_miplib_solution(self.sol, names, values, 0)
            self.assertEqual(lines, self.sol.read_text().splitlines())

    def test_explicit_full_verdict_is_required(self):
        success = "Check SOL: Integrality 1 Constraints 1 Objective 1\n"
        for stdout, code in [(success, 2), ("Read SOL: 1\n", 0),
                             ("Encountered 1 unexpected variables\n" + success, 0),
                             (success + "Check SOL: Integrality 1 Constraints 0 Objective 1\n", 0)]:
            with self.subTest(stdout=stdout, code=code), patch("mip_to_cp.checker.subprocess.run",
                    return_value=subprocess.CompletedProcess([], code, stdout)):
                result = check_original("solchecker", self.work / "in.mps", self.sol, self.work)
                self.assertFalse(result["accepted"])
                self.assertEqual(Path(result["log_path"]).read_text(), stdout)

    def test_official_checker_on_compressed_mps(self):
        executable = os.environ.get("MIPLIB_SOLCHECKER") or shutil.which("solchecker")
        if not executable:
            self.skipTest("Set MIPLIB_SOLCHECKER to run the official checker")
        mps = self.work / "original.mps.gz"
        with gzip.open(mps, "wt") as out:
            out.write(MPS)
        for values, objective, expected in [
            ([1, 0], Fraction(9, 8), True), ([1, 1], Fraction(25, 8), False),
            ([1, 0], Fraction(1), False), ([Fraction(1, 2)] * 2, Fraction(25, 16), False),
        ]:
            with self.subTest(values=values, objective=objective):
                write_miplib_solution(self.sol, ["X", "Y"], values, objective)
                result = check_original(executable, mps, self.sol, self.work)
                self.assertEqual(result["returncode"], 0, result["transcript"])
                self.assertEqual(result["accepted"], expected, result["transcript"])
