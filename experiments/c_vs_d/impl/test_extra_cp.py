"""Offline regression tests for newly imported MPS. Never contact an API endpoint."""
import contextlib
import gzip
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from engine import (CASES, CP_PROMPT, HERE, POLICY, PROMPT, check_reference, cp_guard,
                    file_hash, read_mps, run_case, work_once)


class Script:
    model = "offline"
    wire_api = "chat"

    def __init__(self, *replies):
        self.replies = iter(replies)
        self.tasks = []

    def chat(self, messages, temperature):
        task = json.loads(messages[1]["content"])
        self.tasks.append(task)
        reply = next(self.replies)
        if isinstance(reply, dict):
            return json.dumps(reply)
        return json.dumps(dict(kind="feasible_set", mapping="identity", justification="synthetic fixture",
                               model=reply(task["canonical_model"])))


def identity(model):
    return model


def cp_global(model):
    # On two Boolean indicators, a repeated 1 is already forbidden by the PICK row.
    return 'include "globals.mzn";\n' + model.replace(
        "var int: objective", "constraint all_different_except_0([x[1], x[2]]);\nvar int: objective")


class ExtraTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(contextlib.redirect_stdout(io.StringIO()))
        self.path = self.root / "local.mps.gz"
        fixture = (HERE / "demo.mps").read_bytes().replace(b"  -6   PICK", b"-6.5   PICK")
        self.path.write_bytes(gzip.compress(fixture))
        self.model = read_mps(self.path)
        self.model.write_linear(self.root / "base")
        self.canonical = (self.root / "base/model.mzn").read_text()
        self.extra = dict(instance="local", source_sha256=file_hash(self.path),
                          dzn_sha256=file_hash(self.root / "base/instance.dzn"),
                          matrix=self.model.describe(), tier="P4")
        self.cfg = dict(instance="local", source=str(self.path), extra_case=self.extra, context="matched",
                        base_url="http://invalid.local", model="offline", wire="chat")

    def test_preview_parity_and_group_gate(self):
        for context in ("matched", "extended"):
            previews = {}
            for group in ("C", "D"):
                folder = self.root / (context + group)
                with patch("engine.LLMClient", side_effect=AssertionError("preview used API")):
                    work_once(dict(self.cfg, group=group, context=context, preview=True, folder=folder))
                previews[group] = json.loads((folder / "preview.json").read_text())
                self.assertFalse((folder / "report.json").exists())
            self.assertEqual(previews["C"]["task"], previews["D"]["task"])
            self.assertEqual(previews["C"]["sampling"], previews["D"]["sampling"])
            self.assertEqual(previews["C"]["system"], CP_PROMPT)
            self.assertEqual(previews["D"]["system"], PROMPT)
            self.assertIn("CP-SAT", CP_PROMPT)
            self.assertNotEqual(PROMPT, CP_PROMPT)
        for change in (dict(group="C", extra_case=None, instance=CASES[0]["instance"]),
                       dict(group="D0"), dict(group="A"), dict(group="C", instance="wrong"),
                       dict(group="D", extra_case=dict(self.extra, source_sha256="wrong"))):
            with self.assertRaises(ValueError):
                work_once(dict(self.cfg, **change))

    def test_changed_evidence_rejected_before_model_request(self):
        for key in ("first_task_sha256", "sha256"):
            client = Script()
            with patch("engine.LLMClient", return_value=client), self.assertRaisesRegex(ValueError, "未请求模型"):
                work_once(dict(self.cfg, group="D", folder=self.root/key, expected_input={key:"0"*64}))
            self.assertEqual(client.tasks, [])

    def test_cp_and_mip_independent_native_runs_and_rational_units(self):
        reports = {}
        for group in ("C", "D"):
            client = Script({"query": {"kind": "rows", "start": 1}}, cp_global if group=="C" else identity)
            folder = self.root / group
            # Deliberately inconsistent sibling data must never prompt, retry or veto either arm.
            extra = dict(self.extra, A={"status":"INFEASIBLE"}, C={"marker":"private-other-run"})
            with patch("engine.LLMClient", return_value=client):
                reports[group] = work_once(dict(self.cfg, extra_case=extra, group=group, folder=folder))
            self.assertEqual(len(client.tasks), 2)
            self.assertNotIn("private-other-run", json.dumps(client.tasks))
            report = reports[group]
            self.assertEqual(report, json.loads((folder / "report.json").read_text()))
            result = report["attempts"][-1]
            self.assertTrue(report["valid"], result.get("failure_reason"))
            self.assertEqual(report["group"], group)
            self.assertEqual(report["protocol"]["historical_routing"], "disabled")
            self.assertEqual(result["interaction"]["lookups"], 1)
            self.assertEqual(result["status"], "OPTIMAL")
            self.assertEqual(result["verification"], "PASS")
            self.assertTrue(result["official_checker"]["accepted"])
            self.assertEqual(result["original_objective"], "-5/2")
            self.assertEqual(result["original_bound"], "-5/2")
            snapshots = result["performance"]["checkpoints"]
            self.assertEqual([s["seconds"] for s in snapshots], [60, 300])
            self.assertTrue(all(s["original_objective"] == "-5/2" for s in snapshots))
            self.assertNotIn("values", result)
        self.assertEqual(reports["C"]["sampling"], reports["D"]["sampling"])
        cp = reports["C"]["attempts"][-1]
        self.assertTrue(cp["cp_started"])
        self.assertTrue(cp["model_changed"])
        self.assertEqual(cp["solver_version"], "9.15")
        self.assertEqual(cp["backend_num_workers"], 1)
        self.assertEqual(cp["applied_options"]["time_limit_ms"], 300000)
        self.assertEqual(cp["applied_options"]["random_seed"], 0)
        self.assertEqual(cp["applied_options"]["relative_gap_limit"], 0)
        self.assertEqual(cp["applied_options"]["absolute_gap_limit"], 0)
        self.assertTrue((self.root / "C/trial-1/cp-sat.log").is_file())
        self.assertTrue((self.root / "D/trial-1/highs.log").is_file())
        self.assertEqual(POLICY["historical_routing"], "fixed")

    def test_cp_dependency_guard_and_alternative_projection(self):
        base = self.canonical
        self.assertFalse(cp_guard(base, base))
        for item in ('include "../external.mzn";', 'include "anything.mzn";',
                     'constraint trace("bad", true);', 'constraint read_int() = 1;',
                     "constraint 'read_int'() = 1;", 'constraint length(file_path()) >= 0;',
                     'output [show(x)];', 'constraint trace_stdout(show(x),true);',
                     'constraint true :: mzn_check_annotate;',
                     'function int: sneaky() = 0;'):
            with self.subTest(item=item), self.assertRaises(ValueError):
                cp_guard(base, base.replace("var int: objective", item+"\nvar int: objective"))
        for bad in (base.replace("offset + sum", "offset + 1 + sum"),
                    base.replace("add_to_output", "output_only"),
                    base.replace("solve minimize", "solve maximize")):
            with self.assertRaises(ValueError):
                cp_guard(base, bad)
        def channel(text):
            return text[:text.index("array[1..n] of var int: x")] + (
                "var 0..2: choice;\nvar 0..1: used;\n"
                "array[1..n] of var int: x :: add_to_output = "
                "[bool2int(choice = 1),bool2int(choice = 2),used];\n"
                "constraint (choice != 0) -> (used = 1);\n") + text[text.index("var int: objective"):]
        report = run_case(self.path, self.extra, self.root / "channel", "C", Script(channel), {})
        self.assertTrue(report["valid"], report["attempts"][-1].get("failure_reason"))
        self.assertEqual(report["attempts"][-1]["original_objective"], "-5/2")

    def test_cp_shared_query_budget_and_single_repair(self):
        evidence = {"catalog-description":"synthetic input"}
        q = dict(query=dict(kind="source", source="catalog-description"))
        client = Script(q, {"query":{"kind":"columns"}}, q, {"query":{"kind":"rows"}}, q, identity)
        report = run_case(self.path, self.extra, self.root / "mixed", "C", client, evidence, extended=True)
        self.assertTrue(report["valid"])
        self.assertEqual(len(report["attempts"]), 2)
        self.assertEqual(report["attempts"][0]["interaction"]["lookups"], 4)
        self.assertIn("repair", client.tasks[-1])
        self.assertNotIn("reference", client.tasks[-1])

    def test_guard_and_compiler_failure_never_count_as_proof(self):
        client = Script(lambda m:'include "../private.mzn";\n'+m,
                        lambda m:m.replace("var int: objective","constraint x[1] >= 3;\nvar int: objective"))
        report = run_case(self.path, self.extra, self.root / "bad", "C", client, {})
        self.assertFalse(report["valid"])
        self.assertEqual(len(report["attempts"]), 2)
        self.assertNotIn("private", client.tasks[-1]["repair"]["diagnostic"])
        final = report["attempts"][-1]
        self.assertFalse(final["cp_started"])
        self.assertEqual(final["status"], "COMPILE_INFEASIBLE")
        self.assertIsNone(final["performance"]["checkpoints"][-1]["proof_status"])

    def test_reference_check_is_post_run_only(self):
        client = Script(identity)
        case = dict(self.extra, reference={"status":"opt", "objective":"99991"})
        result = run_case(self.path, case, self.root / "ref", "C", client, {})
        self.assertFalse(result["valid"])
        self.assertEqual(len(client.tasks), 1)
        self.assertNotIn("99991", json.dumps(client.tasks))
        self.assertEqual(result["attempts"][0]["reference_comparison"]["status"], "CONTRADICTION")

    def test_post_budget_proof_not_credited(self):
        run = dict(cp_started=True, verification="PASS", status="OPTIMAL", original_objective="-5/2",
                   original_bound="-5/2", proof_seconds=301, seconds=302, progress=[
                       dict(seconds=50, objective=-2), dict(seconds=90, objective=-5, final_incumbent=True)])
        check_reference(run, self.extra, self.model, 300, group="C")
        first, last = run["performance"]["checkpoints"]
        self.assertEqual(first["original_objective"], "-1")
        self.assertEqual(first["incumbent_status"], "solver_reported")
        self.assertEqual(last["original_objective"], "-5/2")
        self.assertIsNone(last["proof_status"])


if __name__ == "__main__":
    unittest.main()
