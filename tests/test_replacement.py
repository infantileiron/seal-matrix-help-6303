from app.domain.contracts import RECORDS
from app.domain.workflow import apply
from app.errors import Conflict
from tests.support import CatalogCase, PUBLISHER

C12_FIT = next(row for row in RECORDS if row["id"] == "SE-C12")
C12_QUERY = {"text": "窄沿盒装哪个密封圈"}
SWAP_TEXT = "C12 餐盒原 SEAL-S 已停用，由 SEAL-N 替代，使用新型窄沿密封圈。"


class ReplacementWordingTests(CatalogCase):
    def test_part_change_requires_deprecation_and_replacement_wording(self):
        with self.assertRaisesRegex(ValueError, "停用"):
            apply("replace-reference", {"id": "SE-C12", "edition": 1, "part": "SEAL-N",
                                        "text": "C12 餐盒使用新型窄沿密封圈 SEAL-N。"},
                  RECORDS, None, {})

    def test_acknowledged_swap_is_accepted_and_publishes_new_part(self):
        generation = self.seed()
        self.catalog.search(PUBLISHER, C12_QUERY, observe=True)
        payload = {"command": "replace-reference", "expected_generation": generation,
                   "payload": {"id": "SE-C12", "edition": 1, "part": "SEAL-N", "text": SWAP_TEXT}}
        result = self.edit("operate", payload, "swap")
        self.assertIn("SE-C12", result["changed"])
        live = self.catalog.search(PUBLISHER, C12_QUERY)
        self.assertEqual(live["part"], "SEAL-N")
        self.assertEqual(live["items"][0]["id"], "SE-C12")

    def test_silent_swap_via_ingest_is_caught_by_regression_gate(self):
        self.seed()
        self.catalog.search(PUBLISHER, C12_QUERY, observe=True)
        silent = {**C12_FIT, "sequence": 2, "edition": 2, "part": "SEAL-N",
                  "text": "C12 餐盒使用新型窄沿密封圈 SEAL-N。"}
        self.edit("ingest", {"events": [{"id": silent["id"], "sequence": 2, "record": silent}]}, "silent")
        with self.assertRaisesRegex(Conflict, "regression blocks"):
            self.edit("publish", {"expected_generation": 1, "revision": 1}, "blocked")
        self.assertEqual(self.catalog.search(PUBLISHER, C12_QUERY)["part"], "SEAL-S")
