import csv
import tempfile
import unittest
from pathlib import Path
from zipfile import ZipFile

from mip_to_cp.catalog import catalog_rows, load_evidence, select_rows


class CatalogTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def test_priority_scopes_and_index_formats(self):
        base = {
            "实例": "", "Benchmark_v2": "1", "有建模源码或同族模板": "0", "可由AMPL读取": "0",
            "AMPL有对应实例数据": "0", "有MiniZinc源码": "0", "有问题描述": "0",
            "二元变量数": "4", "一般整数变量数": "0", "连续变量数": "0", "约束数": "1",
            "官网简介开头": "Timetabling", "源码语言": "", "数据或状态": "",
        }
        cases = {
            "expert": {"有MiniZinc源码": "1", "有建模源码或同族模板": "1", "数据或状态": "模型自带数据"},
            "expert-data": {"有MiniZinc源码": "1", "有建模源码或同族模板": "1",
                            "数据或状态": "challenge/sample.dzn"},
            "documented-data": {"有问题描述": "1", "数据或状态": "folder/case.dat.gz",
                                "二元变量数": "100"},
            "matrix": {"二元变量数": "12"},
            "mixed": {"连续变量数": "1"},
            "ip": {"Benchmark_v2": "0", "有问题描述": "1"},
            "described": {"有问题描述": "1"},
            "template": {"有建模源码或同族模板": "1", "可由AMPL读取": "1"},
            "with-data": {"有建模源码或同族模板": "1", "可由AMPL读取": "1", "AMPL有对应实例数据": "1"},
        }
        path = self.root / "MIPLIB2017_coverage.csv"
        with path.open("w", encoding="utf-8-sig", newline="") as stream:
            writer = csv.DictWriter(stream, fieldnames=base)
            writer.writeheader()
            for name, changes in cases.items():
                writer.writerow({**base, **changes, "实例": name})
        rows = catalog_rows(path, "benchmark")
        self.assertEqual([(r["instance"], r["tier"]) for r in rows],
                         [("with-data", "P1"), ("template", "P2"), ("documented-data", "P3"),
                          ("described", "P3"), ("expert-data", "P3"), ("expert", "P4"), ("matrix", "P4")])
        self.assertEqual(rows[2]["description"], "Timetabling")
        self.assertEqual([r["tier_reason"] for r in rows[2:5]],
                         ["Problem description and indexed instance data", "Problem description only",
                          "Indexed instance data only"])
        self.assertEqual([r["instance"] for r in rows if r["has_instance_data"]],
                         ["with-data", "documented-data", "expert-data"])
        self.assertEqual(len(catalog_rows(self.root, "collection")), 8)
        bundle = self.root / "offline.zip"
        with ZipFile(bundle, "w") as archive:
            archive.write(path, "MIPLIB2017_index.csv")
        self.assertEqual(rows, catalog_rows(bundle, "benchmark"))

    def test_select_subtiers_and_named_cases(self):
        defaults = {
            "实例": "", "Benchmark_v2": "1", "有建模源码或同族模板": "0", "可由AMPL读取": "0",
            "AMPL有对应实例数据": "0", "有MiniZinc源码": "0", "有问题描述": "1",
            "二元变量数": "1", "一般整数变量数": "0", "连续变量数": "0", "约束数": "1",
            "官网简介开头": "Choose a tour. Solved with Gurobi in 30 seconds.", "数据或状态": "",
            "源码匹配依据": "", "源码在models.zip中的位置": "", "中文问题简介": "旅行商问题",
        }
        source = {"有建模源码或同族模板": "1", "源码在models.zip中的位置": "src/build.cpp"}
        cases = {
            "template": {**source, "可由AMPL读取": "1", "源码匹配依据": "matching family template"},
            "direct": {**source, "源码匹配依据": "matching model and MPS constraint names"},
            "code": source,
            "package": {**source, "源码在models.zip中的位置": "src/family.tar.gz"},
            "data": {"数据或状态": "family/input.dat"},
            "short": {},
            "long": {"官网简介开头": "Find a schedule for every class and assign a room of appropriate size."},
            "secret": {"官网简介开头": "The optimal value is 300.", "中文问题简介": ""},
            "other": {"Benchmark_v2": "0"},
            "mixed": {"连续变量数": "3"},
        }
        path = self.root / "test.csv"
        with path.open("w", encoding="utf-8", newline="") as stream:
            writer = csv.DictWriter(stream, fieldnames=defaults)
            writer.writeheader()
            for name, updates in cases.items():
                writer.writerow({**defaults, **updates, "实例": name})
        rows = select_rows(path, "benchmark")
        self.assertEqual([r["subtier"] for r in rows],
                         ["P2a", "P2b", "P2c", "P2e", "P3a", "P3b", "P3c", "P4"])
        self.assertEqual(rows[-2]["description"], "旅行商问题\nChoose a tour.")
        self.assertEqual(rows[-1]["description"], "")
        selected = select_rows(path, "benchmark", tiers=["P2", "p3B"],
                               names=["long", "long", "template", "direct"], limit=2)
        self.assertEqual([r["instance"] for r in selected], ["long", "template"])
        self.assertEqual(select_rows(path, "benchmark", tiers=["P3b"]), [rows[5]])
        self.assertEqual(select_rows(path, "collection", names=["other"])[0]["instance"], "other")
        for kwargs in ({"names": ["mixed"]}, {"names": ["other"]}, {"names": ["bad"]}, {"names": []},
                       {"names": ["template", "missing"], "limit": 1}, {"names": ["short"], "tiers": ["P2"]},
                       {"limit": 0}, {"tiers": ["P9"]}):
            with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                select_rows(path, "benchmark", **kwargs)

    def test_invalid_index(self):
        path = self.root / "catalog.csv"
        path.write_text("name,scope\nsample,0\n")
        with self.assertRaisesRegex(ValueError, "columns"):
            catalog_rows(path, "benchmark")
        with self.assertRaisesRegex(ValueError, "scope"):
            catalog_rows(path, "wrong")

    def test_output_filter_reference_gate_and_solver_data(self):
        inputs = {
            "intro.md": "Choose an assignment.",
            "model.lp": "Minimize\n Objective: 2 x + 3 y\n",
            "input.dat": "param n := 10;",
            "input.dzn": "n = 10;",
            "source.mod": "param n; var x {1..n} binary;",
            "expert.mzn": "var 1..10: x;\nsolve minimize x;",
            "moved.txt": "include \"reference.mzn\";\nsolve satisfy;",
            "reference.mzn.txt": "var int: x;",
            "model.sol": "x 2",
            "model.optimal-value.txt": "3",
            "results/foo.dat": "x=3;",
            "model.sol.txt": "x 2",
            "miplib-v38.solu": "=best= original 9",
            "disguised.md": "=opt= instance 10",
            "comment.md": "Its optimal objective is 23.",
            "assignment.dat": "# Objective value = 2000\nx 4",
            "report.txt": '{"objective": 10, "variables": {"x": 1}}',
        }
        paths = []
        for name, text in inputs.items():
            path = self.root / name
            path.parent.mkdir(exist_ok=True)
            path.write_text(text, encoding="utf-8")
            paths.append(path)
        allowed = {str(self.root / name): inputs[name] for name in (
            "intro.md", "model.lp", "input.dat", "input.dzn", "source.mod",
        )}
        self.assertEqual(load_evidence(paths), allowed)
        for name in ("expert.mzn", "moved.txt", "reference.mzn.txt"):
            allowed[str(self.root / name)] = inputs[name]
        self.assertEqual(load_evidence(paths, allow_reference_mzn=True), allowed)

    def test_bounded_evidence_and_repeat_paths(self):
        files = []
        for index in range(4):
            path = self.root / f"source{index}.txt"
            path.write_text("结构" * 20000, encoding="utf-8")
            files.append(path)
        evidence = load_evidence([files[0], *files])
        self.assertTrue(all("[TRUNCATED:" in value for value in evidence.values()))
        self.assertEqual(sum(map(len, evidence.values())), 32000)
        self.assertEqual(list(evidence), list(map(str, files[:3])))
