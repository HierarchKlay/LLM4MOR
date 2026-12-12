import json
import unittest
from fractions import Fraction
from types import SimpleNamespace

from mip_to_cp.lookup import lookup, query_page
from mip_to_cp.mps import Row


class MpsLookupTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.model = SimpleNamespace(
            names=[f"col_{j}" for j in range(35)], bounds=[(-2, 10)] * 35,
            costs=[Fraction(-j, 7) for j in range(35)],
            rows=[Row(f"{'even' if i % 2 == 0 else 'odd'}_{i}", None, Fraction(i, 3),
                      tuple((j, Fraction((i + 1) * (j + 1), 5)) for j in range(35)))
                  for i in range(67)],
        )

    def test_row_ids_prefix_exact_numbers_and_term_pages(self):
        page = lookup(self.model, {"kind": "rows", "start": 2, "count": 2, "match": "even"})
        self.assertEqual([e["id"] for e in page["entries"]], [3, 5])
        self.assertEqual(page["next_start"], 7)
        self.assertTrue(page["truncated"])
        first = page["entries"][0]
        self.assertEqual((first["name"], first["lower"], first["upper"]), ("even_2", None, "2/3"))
        self.assertEqual(first["terms"][0], {"column_id": 1, "column_name": "col_0", "coefficient": "3/5"})
        self.assertEqual((len(first["terms"]), first["total"], first["next_offset"]), (32, 35, 32))
        tail = lookup(self.model, {"kind": "rows", "start": 3, "count": 1, "offset": 32})["entries"][0]
        self.assertEqual([x["column_id"] for x in tail["terms"]], [33, 34, 35])
        self.assertIsNone(tail["next_offset"])

    def test_column_incident_pagination_has_no_missing_or_duplicate_rows(self):
        query = {"kind": "columns", "match": "col_34", "count": 1}
        incident_ids = []
        for offset in [0, 32, 64]:
            result = lookup(self.model, dict(query, offset=offset))
            self.assertFalse(result["truncated"])
            entry = result["entries"][0]
            self.assertEqual((entry["id"], entry["total"], entry["objective_coefficient"]), (35, 67, "-34/7"))
            self.assertEqual((entry["lower"], entry["upper"]), ("-2", "10"))
            self.assertLessEqual(len(entry["incidents"]), 32)
            self.assertTrue(entry["truncated"])
            incident_ids.extend(x["row_id"] for x in entry["incidents"])
        self.assertEqual(incident_ids, list(range(1, 68)))
        self.assertEqual(entry["incidents"][-1], {"row_id": 67, "row_name": "even_66", "coefficient": "469"})
        self.assertIsNone(entry["next_offset"])

    def test_small_prompt_page_preserves_both_query_cursors(self):
        source = lookup(self.model, {"kind": "rows", "count": 12})
        page = json.loads(query_page(source, 700))
        self.assertEqual(page["next_start"], 2)
        row = page["entries"][0]
        self.assertEqual(row["next_offset"], len(row["terms"]))
        self.assertGreater(len(row["terms"]), 0)
        self.assertEqual(len(source["entries"]), 12)
        self.assertEqual(len(source["entries"][0]["terms"]), 32)

    def test_no_match_or_out_of_range(self):
        for query in [{"kind": "rows", "match": "Even"}, {"kind": "columns", "start": 36}]:
            self.assertEqual(lookup(self.model, query)["entries"], [])
        entry = lookup(self.model, {"kind": "columns", "count": 1, "offset": 100})["entries"][0]
        self.assertEqual(entry["incidents"], [])
        self.assertIsNone(entry["next_offset"])

    def test_invalid_and_unbounded_queries(self):
        for values in ({"count": 13}, {"count": True}, {"offset": -1}, {"start": 0},
                       {"kind": "other"}, {"offset": 0.5}, {"unbounded": True}):
            with self.subTest(values=values), self.assertRaises(ValueError):
                lookup(self.model, {"kind": "rows", **values})


if __name__ == "__main__":
    unittest.main()
