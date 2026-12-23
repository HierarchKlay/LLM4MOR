"""Declaration checks without a compiler, solver or model service."""
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from helper_names import check_helpers


class HelperNamesTest(unittest.TestCase):
    def test_definitions_and_calls(self):
        self.assertEqual(check_helpers("% predicate bad;\nconstraint forall(i in 1..3)(x[i] <= 2);"), [])
        source = """function array [int] of var int: shifted(array [int] of var int: a) =
             [v+1 | v in a];
           /* predicate int_times(); */
           predicate cap(var int: i, var int: j) = i + j <= 1;
           predicate choose() = cap(x[1],x[2]);
           constraint choose();
        """
        self.assertEqual(check_helpers(source), ["predicate", "function"])
        self.assertEqual(check_helpers(
            "function record(int: a, int: b): my_pair(int: i) = (a:i,b:i);"), ["function"])
        self.assertEqual(check_helpers("predicate int_capacity(var int: i) = i <= 3;"), ["predicate"])

    def test_guard_without_stdlib(self):
        with patch.dict(os.environ, {"MZN_STDLIB_DIR": ""}):
            for decl in ("predicate int_lin_le(array [int] of int: a) = true;",
                         "function var bool: /*ok*/ int_times(var int: i) = true;",
                         "function var int: sum(array[int] of var int: a) = 0;",
                         "test forall(array[int] of bool: a) = true;",
                         "predicate missing(var int: i) /* = true */;",
                         "predicate empty_body(var int: i) = /* see model */;",
                         "function var bool: pending(int: i) :: ann(i=0);"):
                with self.subTest(decl=decl), self.assertRaisesRegex(ValueError, r"^D helper: model\.mzn:2 "):
                    check_helpers("% prior line\n" + decl)

    def test_current_runtime_names(self):
        with TemporaryDirectory() as folder, patch.dict(os.environ, {"MZN_STDLIB_DIR": folder}):
            std = Path(folder) / "std" / "stdlib"
            std.mkdir(parents=True)
            (std / "local.mzn").write_text("/* predicate ignored(); */\nfunction var int:\n  native_op(var int: i);")
            with self.assertRaisesRegex(ValueError, "^D helper: .*native_op"):
                check_helpers("function var int: native_op(var int: a) = 0;")
            self.assertEqual(check_helpers("predicate ignored() = native_op(1) == 0;"), ["predicate"])
