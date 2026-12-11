import gzip
import importlib.util
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch, Mock
from types import SimpleNamespace

from mip_to_cp.mip_baseline import _MipProgress, solve_mip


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
                    result = solve_mip(path, directory, seconds=5, workers=workers, seed=19)
                    self.assertEqual(result["status"], "OPTIMAL", result)
                    self.assertEqual(result["values"], {"choose_A": 0.0, "choose_B": 1.0})
                    self.assertEqual(result["objective"], 3.0)
                    self.assertEqual(result["bound"], 3.0)
                    self.assertEqual(result["applied_options"]["threads"], workers)
                    self.assertEqual(result["applied_options"]["random_seed"], 19)
                    self.assertEqual(result["applied_options"]["mip_abs_gap"], 0.0)
                    self.assertEqual(result["applied_options"]["mip_rel_gap"], 0.0)
                    self.assertLess(result["applied_options"]["time_limit"], 5)
                    self.assertGreaterEqual(result["input_seconds"], result["read_model_seconds"])
                    self.assertAlmostEqual(result["seconds"], result["input_seconds"] + result["solve_seconds"])
                    if result["progress_complete"]:
                        self.assertIsNotNone(result["first_solution_seconds"])
                        self.assertLessEqual(result["first_solution_seconds"], result["seconds"])
                    self.assertTrue(any(e.get("final_incumbent") and e["objective"] == 3
                                        for e in result["progress"]))
                    json.dumps(result, allow_nan=False)

    def test_read_exhausts_budget_without_starting_native_search(self):
        solver = Mock()
        solver.setOptionValue.return_value = "ok"
        values = {"presolve": "choose", "parallel": "choose", "mip_feasibility_tolerance": 1e-6,
                  "primal_feasibility_tolerance": 1e-7}
        solver.setOptionValue.side_effect = lambda key, val: values.update({key: val}) or "ok"
        solver.getOptionValue.side_effect = lambda key: ("ok", values[key])
        clock = [0.0]

        def slow_read(path):
            clock[0] += 2
            return "ok"

        solver.readModel.side_effect = slow_read
        api = SimpleNamespace(Highs=lambda: solver, HighsStatus=SimpleNamespace(kOk="ok", kError="error"))
        with patch.dict(sys.modules, {"highspy": api}), patch(
                "mip_to_cp.mip_baseline.time.perf_counter", side_effect=lambda: clock[0]):
            result = solve_mip(Path("model.mps"), Path("."), seconds=1, workers=1)
        solver.run.assert_not_called()
        self.assertEqual(result["status"], "UNKNOWN")
        self.assertEqual(result["seconds"], 2)
        self.assertEqual(result["input_seconds"], 2)
        self.assertEqual(result["solve_seconds"], 0)
        self.assertIsNone(result["objective"])
        self.assertIsNone(result["bound"])

    def test_progress_marks_only_the_assignment_returned_to_the_verifier(self):
        result = dict(progress=[], first_solution_seconds=None, seconds=4, objective=2, bound=2,
                      progress_complete=True)
        recorder = _MipProgress(result, started=10)
        event = SimpleNamespace(data_out=SimpleNamespace(mip_dual_bound=float("-inf"),
                                                         mip_primal_bound=2, mip_solution=[1, 0]))
        with patch("mip_to_cp.mip_baseline.time.perf_counter", return_value=11):
            recorder.record(event, incumbent=True)
        recorder.finish([0, 1])  # Same objective, different vector.
        self.assertEqual(result["first_solution_seconds"], 1)
        self.assertEqual(result["progress"], [{"seconds": 1, "objective": 2},
                                               {"seconds": 4, "objective": 2, "bound": 2,
                                                "final_incumbent": True}])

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
