import gzip
import json
import tempfile
import unittest
from pathlib import Path

from mip_to_cp.generate import (DATA_PREVIEW, EVIDENCE_LIMIT, QUERY_LIMIT, SUMMARY_LIMIT,
                                generate, matrix_evidence, validate_candidate)


BASE = """int: n; array[1..n] of var 0..1: x;
var int: objective = sum(x);
solve minimize objective;
"""


def answer(kind="feasible_set", model=BASE, justification="The rows and objective are unchanged."):
    return json.dumps({"kind": kind, "model": model, "justification": justification})


class ScriptedClient:
    def __init__(self, replies):
        self.replies = iter(replies)

    def chat(self, messages, temperature):
        return next(self.replies)


class GenerateTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)
        self.model = self.directory / "model.mzn"
        self.data = self.directory / "instance.dzn"
        self.model.write_text(BASE)
        self.data.write_bytes(b"n = 2;\r\n")

    def run_model(self, replies, **kwargs):
        return generate(self.directory, client=ScriptedClient(replies),
                        summary={"n_variables": 2}, evidence={}, **kwargs)

    def test_success_then_repair_preserves_original_data_and_baseline(self):
        first = BASE + "% Equivalent form.\n"
        self.run_model([answer(model=first)])
        second = BASE.replace("solve minimize", "constraint x[1] <= x[2];\nsolve minimize")
        reason = "Order symmetric columns by swapping them, preserving the cost and all-zero optimum."
        result = self.run_model([answer("optimality_only", second, reason)], feedback="Revise symmetry.")
        self.assertEqual(result, {"kind": "optimality_only", "justification": reason})
        self.assertEqual(self.model.read_text(), second)
        self.assertEqual(self.data.read_bytes(), b"n = 2;\r\n")
        attempt = self.directory / "llm/attempt-002"
        task = json.loads(json.loads((attempt / "prompt.json").read_text())[1]["content"])
        self.assertEqual(task["canonical_model"], BASE)
        self.assertEqual(task["repair"]["current_candidate"], first)
        self.assertEqual(task["instance_data"]["coverage"], "complete")
        self.assertEqual(json.loads((attempt / "classification.json").read_text()), result)
        self.assertTrue((self.directory / "llm/attempt-001/reply.txt").exists())

    def test_optimum_default_and_mapping_carried_into_repair(self):
        reply = {"mapping": "x is the original vector; any auxiliary values are ignored.",
                 "justification": "All constraints are retained.", "model": BASE}
        result = self.run_model([json.dumps(reply)])
        self.assertEqual(result["kind"], "optimality_only")
        self.assertEqual(result["mapping"], reply["mapping"])
        self.run_model([answer()], feedback="Check the projection.")
        prompt = self.directory / "llm/attempt-002/prompt.json"
        messages = json.loads(prompt.read_text())
        repair = json.loads(messages[1]["content"])["repair"]
        self.assertIn(reply["mapping"], repair["previous_claim_and_mapping"])
        self.assertIn("all_different_except_0", messages[0]["content"])
        with self.assertRaisesRegex(ValueError, "mapping"):
            validate_candidate(dict(reply, mapping=[]))

    def test_matrix_excerpts_are_bounded_and_skip_solutions_and_paths(self):
        source = self.directory / "input.mps.gz"
        source.write_bytes(gzip.compress(b"* optimal objective: 901234\nROWS\n E choose\nCOLUMNS\n"
                                         b" x choose 1 $ solution: 901234\nENDATA\n"))
        fzn = self.directory / "model.fzn"
        fzn.write_text("% Command line invocation: /home/private/tool\n"
                       + "array [1..10000] of int: a = [" + "1," * 10000 + "2];\n"
                       + "constraint int_lin_le(a,x,1);\nsolve minimize objective;\n")
        (self.directory / "solver.jsonl").write_text('{"objective": 901234}')
        self.assertEqual(matrix_evidence(source, self.directory, "summary"), {})
        samples = matrix_evidence(source, self.directory, "both")
        self.assertEqual(set(samples), {"original.mps", "B-linear/model.fzn"})
        self.assertIn("choose", samples["original.mps"])
        self.assertIn("int_lin_le", samples["B-linear/model.fzn"])
        self.assertNotIn("/home/private", str(samples))
        self.assertNotIn("901234", str(samples))
        self.assertLess(len(str(samples)), 1500)
        fzn.unlink()
        self.assertEqual(matrix_evidence(source, self.directory, "fzn"), {})
        source.write_bytes(gzip.compress(b"ROWS\n E row\nCOLUMNS\n solution: 901234\n"))
        self.assertEqual(matrix_evidence(source, self.directory, "mps"), {})

    def test_large_matrix_uses_structural_examples_and_redistributes_evidence(self):
        self.data.write_bytes(b"0" * (DATA_PREVIEW + 1))
        summary = {"row_examples": [{"index": i, "columns": [1, 2]} for i in range(1000)]}
        attachments = {"description": "short", "model.mod": "M" * 12000, "data.dat": "T" * 7685}
        generate(self.directory, client=ScriptedClient([answer()]), summary=summary, evidence=attachments)
        log = self.directory / "llm/attempt-001/prompt.json"
        task = json.loads(json.loads(log.read_text())[1]["content"])
        self.assertNotIn("prefix", task["instance_data"])
        self.assertTrue(task["summary"]["truncated"])
        self.assertLessEqual(len(json.dumps(task["summary"])), SUMMARY_LIMIT)
        files = task["supplemental_evidence"]["files"]
        self.assertLessEqual(sum(len(f["text"]) for f in files), EVIDENCE_LIMIT)
        self.assertEqual(files[1]["text"], attachments["model.mod"])

    def test_reject_invalid_claim_and_do_not_publish_partial_model(self):
        for reply in [answer("unclassified"), answer(justification=""), '{"kind":', "null",
                      '{"query":{},"model":"foo"}', '{"model":"x","model":"y"}']:
            with self.subTest(reply=reply), self.assertRaises(ValueError):
                self.run_model([reply])
            self.assertEqual(self.model.read_text(), BASE)
        self.run_model([answer()], feedback="Return a valid response.")
        prompt = self.directory / "llm/attempt-007/prompt.json"
        task = json.loads(json.loads(prompt.read_text())[1]["content"])
        self.assertEqual(task["repair"]["previous_invalid_reply"], '{"model":"x","model":"y"}')

    def test_queries_and_partial_context_are_auditable(self):
        data = b"x" * (DATA_PREVIEW + 100)
        self.data.write_bytes(data)
        queried = []

        def lookup(q):
            queried.append(q)
            return {"bounds": [0, 1]}

        self.run_model(['{"query":{"kind":"columns","match":"item"}}', answer()], lookup=lookup)
        self.assertEqual(queried, [{"kind": "columns", "start": 1, "count": 4, "match": "item", "offset": 0}])
        prompt = self.directory / "llm/attempt-001/prompt-2.json"
        messages = json.loads(prompt.read_text())
        self.assertEqual(json.loads(messages[1]["content"])["instance_data"]["omitted_bytes"], 100)
        self.assertEqual(json.loads(json.loads(messages[-1]["content"])["result"]), {"bounds": [0, 1]})
        self.assertEqual(self.data.read_bytes(), data)
        self.assertTrue((prompt.parent / "query-1.txt").exists())

    def test_curated_candidate_interface_and_objective_direction(self):
        annotated = ('include "globals.mzn"; % solve maximize other;\n/* solve satisfy; */\n'
                     + BASE.replace('solve minimize objective;', 'solve :: seq_search([]) minimize (objective);'))
        candidate = json.loads(answer(model=annotated))
        self.assertEqual(validate_candidate(candidate, sense="MIN"), candidate)
        for bad_model, reason in [(annotated.replace("minimize (objective)", "maximize objective"), "sense"),
                                  (BASE.replace("minimize objective", "minimize -objective"), "by name"),
                                  (BASE.replace("var int: objective", "var int: fake"), "declaration"),
                                  (BASE.replace("of var 0..1: x", "of var 0..1: y"), "declaration")]:
            with self.subTest(reason=reason), self.assertRaisesRegex(ValueError, reason):
                validate_candidate(json.loads(answer(model=bad_model)), sense="min")

    def test_only_self_contained_models_and_standard_globals(self):
        def check(prefix):
            return validate_candidate(json.loads(answer(model=prefix + "\n" + BASE)), sense="min")

        check('% include "local.mzn";\n/* include "instance.dzn"; */\n'
              'string: message = "include or file_path()";\n'
              'include /* standard */ "globals.mzn" /* end */ ;\ninclude "cumulative.mzn";')
        for statement in ['include "model.mzn";', 'include "my_global.mzn";',
                          'include "instance.dzn";', 'include "../std/globals.mzn";',
                          'include "/absolute/name.mzn";', 'include "local/../globals.mzn";',
                          'include "globals.mzn" ++ "";', r'include "global\(suffix).mzn";',
                          'include source_name;', 'string: p = file_path();', r'string: p = "\(file_path())";']:
            with self.subTest(statement=statement), self.assertRaises(ValueError):
                check(statement)

    def test_query_limit_enforced(self):
        query = '{"query":{"kind":"rows"}}'
        with self.assertRaisesRegex(ValueError, "No more"):
            self.run_model([query] * (QUERY_LIMIT + 1), lookup=lambda query: {})
        self.assertTrue((self.directory / f"llm/attempt-001/prompt-{QUERY_LIMIT+1}.json").exists())
        self.assertEqual(self.model.read_text(), BASE)

    def test_bad_query_never_reaches_lookup(self):
        query = '{"query":{"kind":"rows","count":true}}'
        with self.assertRaisesRegex(ValueError, "integer"):
            self.run_model([query], lookup=lambda query: self.fail("unexpected lookup"))


if __name__ == "__main__":
    unittest.main()
