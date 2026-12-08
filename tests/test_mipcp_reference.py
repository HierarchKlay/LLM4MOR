from pathlib import Path
import tempfile
import unittest

from mip_to_cp.reference import compare_reference, read_references


class ReferenceTest(unittest.TestCase):
    def test_parse_all_official_markers(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "sample.solu"
            path.write_text("# comment\n=opt= a 3.00000001\n=best= b -5e-1\n"
                            "=inf= c\n=unkn= d\n=unbd= e\n=feas= f\n")
            refs = read_references(path)
            self.assertEqual(refs["a"], {"status": "opt", "objective": "3.00000001"})
            self.assertEqual(refs["b"]["objective"], "-5e-1")
            self.assertTrue(all(refs[name]["objective"] is None for name in "cdef"))
            for content in ("=opt= a nan", "=best= b", "=other= c", "=inf= c\n=opt= c 2"):
                with self.subTest(content=content):
                    path.write_text(content)
                    with self.assertRaises(ValueError):
                        read_references(path)

    def compare(self, run_status, value, kind, target=None, sense="min", verification="PASS"):
        run = dict(status=run_status, original_objective=value, verification=verification)
        return compare_reference(run, dict(status=kind, objective=target), sense)["status"]

    def test_best_is_incumbent_and_uses_objective_direction(self):
        for sense, better, worse in [("min", "-5/2", "-1"), ("max", "-1", "-5/2")]:
            with self.subTest(sense=sense):
                self.assertEqual(self.compare("OPTIMAL", better, "best", "-2", sense), "IMPROVED_BEST_KNOWN")
                self.assertEqual(self.compare("FEASIBLE", better, "opt", "-2", sense), "CONTRADICTION")
                self.assertEqual(self.compare("FEASIBLE", worse, "best", "-2", sense), "CONSISTENT")
                self.assertEqual(self.compare("OPTIMAL", worse, "best", "-2", sense), "CONTRADICTION")
                self.assertEqual(self.compare("FEASIBLE", "-2", "best", "-2", sense), "MATCH")

    def test_exact_math_and_miplib_absolute_relative_boundaries(self):
        self.assertEqual(self.compare("FEASIBLE", "1/10000", "opt", "0"), "MATCH")
        self.assertEqual(self.compare("OPTIMAL", "1000001", "opt", "1e6"), "MATCH")
        self.assertEqual(self.compare("OPTIMAL", "1000001.00001", "opt", "1e6"), "CONTRADICTION")
        self.assertEqual(self.compare("OPTIMAL", "0.00010001", "opt", "0"), "CONTRADICTION")

    def test_feasibility_and_incomplete_runs(self):
        self.assertEqual(self.compare("FEASIBLE", "3", "inf"), "CONTRADICTION")
        self.assertEqual(self.compare("INFEASIBLE", None, "best", "1"), "CONTRADICTION")
        self.assertEqual(self.compare("INFEASIBLE", None, "inf"), "MATCH")
        self.assertEqual(self.compare("UNBOUNDED", None, "best", "0"), "CONSISTENT")
        self.assertEqual(self.compare("UNBOUNDED", None, "unbd"), "MATCH")
        self.assertEqual(self.compare("OPTIMAL", "0", "unbd"), "CONTRADICTION")
        self.assertEqual(self.compare("FEASIBLE", "0", "feas"), "CONSISTENT")
        self.assertEqual(self.compare("UNKNOWN", None, "opt", "1"), "NO_COMPARISON")
        self.assertEqual(self.compare("FEASIBLE", "0", "best", "1", verification="FAIL"), "NO_COMPARISON")
        self.assertEqual(compare_reference({}, None, "max")["status"], "NO_COMPARISON")


if __name__ == "__main__":
    unittest.main()
