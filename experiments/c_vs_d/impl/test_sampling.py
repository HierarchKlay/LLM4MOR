"""Synthetic snapshots only. These tests never contact a model or run a solver."""
import gzip
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from zipfile import ZipFile

from mip_to_cp.generate import (DATA_PREVIEW, EVIDENCE_FILE_LIMIT, EVIDENCE_LIMIT, QUERY_LIMIT,
                                QUERY_RESULT_LIMIT, generate, preview_input, validate_candidate)
from mip_to_cp.lookup import lookup
from mip_to_cp.mps import read_mps
from mip_to_cp.sampling import evidence_stats, indexed_evidence, source_context, source_page


class Scripted:
    def __init__(self, *queries):
        self.pending = iter(queries)
        self.responses = []

    def chat(self, messages, temperature):
        if len(messages) > 2:
            self.responses.append(json.loads(messages[-1]["content"]))
        query = next(self.pending, None)
        if query is not None:
            return json.dumps({"query": query})
        task = json.loads(messages[1]["content"])
        return json.dumps(dict(kind="feasible_set", justification="测试", mapping="x",
                               model=task["canonical_model"]))


class SamplingTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.input = self.root / "input"
        self.model = read_mps(Path(__file__).with_name("demo.mps"))
        self.model.write_linear(self.input)
        self.summary = self.model.describe()
        self.files = self.root / "models"
        self.files.mkdir()

    def ask(self, client, evidence, extended=True):
        return generate(self.input, client=client, summary=self.summary, evidence=evidence,
                        lookup=lambda q: lookup(self.model, q), extended=extended)

    def test_indexed_samples_and_shared_query_log(self):
        original = "FIRST" + "甲" * 14500 + "HIDDEN_片段" + "乙" * 15500 + "MID" + "丙" * 30000 + "LAST"
        (self.files / "secret-family.mod").write_text(original)
        (self.files / "secret.dat.gz").write_bytes(gzip.compress(b"param n := 42;"))
        row = dict(description="Model of a family", source_location="secret-family.mod", data_note="secret.dat.gz")
        evidence = indexed_evidence(row, self.files)
        preview = preview_input(self.input, self.summary, evidence)
        self.assertFalse((self.input / "llm").exists())
        self.assertNotIn("secret", json.dumps(preview))
        files = preview["supplemental_evidence"]["files"]
        self.assertEqual(len(files), 3)
        sample = files[1]
        self.assertEqual(sample["source"], "input-2")
        self.assertEqual(sample["received_chars"], len(original))
        self.assertLessEqual(len(sample["text"]), EVIDENCE_FILE_LIMIT)
        for marker in ("FIRST", "MID", "LAST"):
            self.assertIn(marker, sample["text"])
        self.assertNotIn("HIDDEN", sample["text"])
        self.assertEqual(files[2]["text"], "param n := 42;")
        client = Scripted(dict(kind="source", source="input-2", match="HIDDEN", count=9),
                          dict(kind="columns", start=1, count=1),
                          dict(kind="source", source="input-2", offset=14512, count=2),
                          dict(kind="rows", start=1, count=1))
        self.ask(client, evidence)
        self.assertEqual([x["remaining_queries"] for x in client.responses], [3, 2, 1, 0])
        first = json.loads(client.responses[0]["result"])
        self.assertEqual(first["text"], "HIDDEN_片段")
        self.assertEqual(first["next_offset"], 14514)
        self.assertEqual(json.loads(client.responses[2]["result"])["text"], "片段")
        attempt = self.input / "llm/attempt-001"
        self.assertEqual(json.loads(json.loads((attempt / "prompt.json").read_text())[1]["content"]), preview)
        calls = json.loads((attempt / "calls.json").read_text())["calls"]
        self.assertEqual([r.get("query_kind") for r in calls], ["source", "columns", "source", "rows", None])
        self.assertEqual([r["result_chars"] for r in calls[:-1]], [len(x["result"]) for x in client.responses])
        stats = evidence_stats(evidence)
        self.assertEqual(stats["partial_files"], 1)
        self.assertEqual(stats["files"], 3)
        self.assertNotIn("HIDDEN", json.dumps(stats))
        self.assertNotEqual(stats["sha256"], evidence_stats({**evidence, "input-2": original.replace("片", "新")})["sha256"])

    def test_legacy_context_is_prefix_only_and_rejects_source(self):
        (self.files / "family.mod").write_text("X" * 18000 + "END")
        evidence = indexed_evidence(dict(source_location="family.mod"), self.files, extended=False)
        preview = preview_input(self.input, self.summary, evidence, extended=False)
        sample = preview["supplemental_evidence"]["files"][0]
        self.assertEqual(set(sample), {"source", "text", "received_chars"})
        self.assertEqual(sample["received_chars"], 12000)
        self.assertIn("[TRUNCATED:", sample["text"])
        self.assertNotIn("END", sample["text"])
        self.assertNotIn('"kind":"source"', preview["lookup"])
        self.assertEqual(evidence_stats(evidence, False)["partial_files"], 1)
        with self.assertRaisesRegex(ValueError, "Invalid lookup"):
            self.ask(Scripted(dict(kind="source", source="input-1")), evidence, extended=False)

    def test_claim_and_mapping_are_explicit_even_for_identity(self):
        canonical = (self.input / "model.mzn").read_text()
        value = dict(kind="feasible_set", mapping="Identity", justification="same", model=canonical)
        self.assertEqual(validate_candidate(value), value)
        for field in ("kind", "mapping"):
            for bad in (None, False, "", " ", [], {}):
                with self.subTest(field=field, bad=bad), self.assertRaisesRegex(ValueError, field):
                    validate_candidate({**value, field: bad})
            with self.assertRaisesRegex(ValueError, field):
                validate_candidate({k:v for k,v in value.items() if k != field})
        with self.assertRaisesRegex(ValueError, "kind"):
            validate_candidate({**value, "kind": "identity"})

    def test_blind_filter_before_sampling_and_lookup(self):
        nested = io.BytesIO()
        with ZipFile(nested, "w") as out:
            out.writestr("family/ref.mzn", "solve satisfy;")
            out.writestr("family/data.dzn", "n = 7;")
        bundle = self.root / "models.zip"
        with ZipFile(bundle, "w") as out:
            out.writestr("nested.zip", nested.getvalue())
            out.writestr("answer.sol.txt", "forbidden")
            out.writestr("../bad.lp", "forbidden")
            out.writestr("secret.mod", "a" * 24000 + "\noptimal objective: 2929")
            out.writestr("renamed.txt", "solve maximize cost;")
            out.writestr("runs/report.mod", "forbidden")
            out.writestr("guide.txt", "mipcp_postrun_lessons")
            out.writestr("clean.lp", "Maximize y")
        row = dict(source_location=("nested.zip!family/ref.mzn|answer.sol.txt|../bad.lp|secret.mod|"
                                    "renamed.txt|runs/report.mod|guide.txt|clean.lp"),
                   data_note="family/data.dzn")
        evidence = indexed_evidence(row, bundle)
        self.assertEqual(list(evidence.values()), ["Maximize y", "n = 7;"])
        (self.files / "one.mod").symlink_to(self.input / "model.mzn")
        self.assertEqual(indexed_evidence(dict(source_location="one.mod"), self.files), {})
        self.assertEqual(indexed_evidence(dict(source_location="../input/model.mzn"), self.files), {})
        with self.assertRaisesRegex(ValueError, "source handle"):
            self.ask(Scripted(dict(kind="source", source="../../etc/passwd")), evidence)

    def test_budget_is_shared_and_invalid_page_never_reaches_matrix(self):
        query = dict(kind="source", source="catalog-description")
        client = Scripted(query, dict(kind="rows"), dict(kind="columns"), query, query)
        with self.assertRaisesRegex(ValueError, "No more"):
            self.ask(client, {"catalog-description": "X"})
        self.assertEqual(len(client.responses), QUERY_LIMIT)
        self.assertIn("final candidate", client.responses[-1]["instruction"])
        for extra in (dict(path="/tmp"), dict(count=True), dict(offset=-1), dict(offset=4),
                      dict(match="x" * 201), dict(count=12001), dict(source=None)):
            with self.subTest(extra=extra), self.assertRaises(ValueError):
                source_page({**query, **extra}, {"catalog-description": "XYZ"}, QUERY_RESULT_LIMIT)

    def test_page_cursor_literal_match_and_escaped_json(self):
        text = "x(.)y" + "\x01" * 16000
        sources = {"input-1": text}
        q = dict(kind="source", source="input-1", match="(.)", count=12000)
        encoded = source_page(q, sources, QUERY_RESULT_LIMIT)
        self.assertLessEqual(len(encoded), QUERY_RESULT_LIMIT)
        first = json.loads(encoded)
        self.assertEqual(first["offset"], 1)
        self.assertEqual(first["text"], text[1:first["next_offset"]])
        second = json.loads(source_page({**q, "match": "", "offset": first["next_offset"]},
                                        sources, QUERY_RESULT_LIMIT))
        self.assertEqual(first["text"] + second["text"], text[1:second["next_offset"]])
        missing = json.loads(source_page({**q, "match": ".*"}, sources, QUERY_RESULT_LIMIT))
        self.assertFalse(missing["found"])
        self.assertIsNone(missing["next_offset"])
        self.assertEqual(missing["text"], "")

    def test_size_limits_and_matrix_only_protocol(self):
        (self.input / "instance.dzn").write_bytes(b"a" * (DATA_PREVIEW + 1))
        preview = preview_input(self.input, self.summary, {})
        self.assertIn("row_examples", preview["summary"])
        self.assertNotIn("prefix", preview["instance_data"])
        self.assertNotIn('"kind":"source"', preview["lookup"])
        self.assertEqual(preview, preview_input(self.input, self.summary, {}, False))
        files = {f"item-{i}.dat": "v" * 20000 for i in range(15)}
        page, sources = source_context(files)
        self.assertEqual(page["omitted_files"], 3)
        self.assertEqual(len(sources), 12)
        self.assertLessEqual(sum(len(f["text"]) for f in page["files"]), EVIDENCE_LIMIT)
        with self.assertRaises(ValueError):
            source_page(dict(kind="source", source="input-13"), sources, QUERY_RESULT_LIMIT)
        (self.files / "large.dat").write_text("v" * 20000 + "UNAVAILABLE")
        with patch("mip_to_cp.attachments._EXTENDED_CHARS", 16000):
            data = indexed_evidence(dict(data_note="large.dat"), self.files)
        page, sources = source_context(data)
        self.assertTrue(page["files"][0]["prefix_only"])
        self.assertNotIn("UNAVAILABLE", sources["input-1"])
        self.assertNotIn("[TRUNCATED:", sources["input-1"])
        self.assertEqual(len(sources["input-1"]), page["files"][0]["received_chars"])


if __name__ == "__main__":
    unittest.main()
