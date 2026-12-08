from app.domain.contracts import POLICY, RECORDS
from app.errors import BusinessError, Conflict, Forbidden
from app.regression import (
    BLOCKING_VERDICTS, PART_SWAP, REPOINTED, UNANSWERED, UNCHANGED, UNACKNOWLEDGED,
)
from tests.support import CatalogCase, EDITOR, PUBLISHER, VIEWER

C12_FIT = next(row for row in RECORDS if row["id"] == "SE-C12")
C12_QUERY = {"text": "窄沿盒装哪个密封圈"}
SWAP_TEXT = "C12 餐盒原 SEAL-S 已停用，由 SEAL-N 替代，使用新型窄沿密封圈。"


class RegressionTests(CatalogCase):
    def observe(self, query=C12_QUERY, actor=VIEWER):
        result = self.catalog.search(actor, query, observe=True)
        self.assertTrue(result["items"])
        return result

    def ingest(self, record, sequence=None):
        sequence = record.get("sequence", 2) if sequence is None else sequence
        return self.edit("ingest", {"events": [{"id": record["id"], "sequence": sequence,
                         "record": record}]}, f"ingest-{record['id']}-{sequence}")

    def withdraw(self, record, sequence):
        return self.edit("ingest", {"events": [{"id": record["id"], "sequence": sequence,
                         "withdrawn": True}]}, f"withdraw-{record['id']}-{sequence}")

    def publish_draft(self, key="publish", **extra):
        generation = self.catalog.status()["generation"]
        body = {"expected_generation": generation, "revision": 1, **extra}
        return self.edit("publish", body, key)

    def test_only_opened_queries_are_sampled(self):
        self.seed()
        # 未 observe 的搜索不会进入回归样本。
        self.catalog.search(VIEWER, C12_QUERY)
        report = self.catalog.regression(EDITOR)
        self.assertEqual(report["sampled"], 0)
        self.observe()
        report = self.catalog.regression(EDITOR)
        self.assertEqual(report["sampled"], 1)
        # 同一条问法点开多次只算一个样本。
        self.observe()
        self.assertEqual(self.catalog.regression(EDITOR)["sampled"], 1)

    def test_report_names_box_and_credential_but_never_the_part_number(self):
        self.seed()
        self.observe()
        self.ingest({**C12_FIT, "sequence": 2, "edition": 2, "part": "SEAL-N", "text": SWAP_TEXT})
        report = self.catalog.regression(EDITOR)
        case = report["cases"][0]
        self.assertEqual(case["before_top"], "SE-C12")
        self.assertEqual(case["after_top"], "SE-C12")
        self.assertNotIn("part", case)
        # 圈号只在内部判定使用，不得出现在对外报告的任何字段里。
        import json
        self.assertNotIn("SEAL-N", json.dumps(report, ensure_ascii=False))
        self.assertNotIn("SEAL-S", json.dumps(report, ensure_ascii=False))

    def test_acknowledged_part_swap_passes_and_answers_the_new_part(self):
        self.seed()
        self.observe()
        self.ingest({**C12_FIT, "sequence": 2, "edition": 2, "part": "SEAL-N", "text": SWAP_TEXT})
        report = self.catalog.regression(EDITOR)
        self.assertEqual(report["cases"][0]["verdict"], PART_SWAP)
        self.assertEqual(report["blocking"], [])
        # 正常换件不应被拦下。
        result = self.publish_draft("swap-release")
        self.assertGreater(result["generation"], 0)
        live = self.catalog.search(VIEWER, C12_QUERY)
        self.assertEqual(live["part"], "SEAL-N")
        self.assertEqual(live["items"][0]["id"], "SE-C12")

    def test_part_swap_without_deprecation_wording_is_blocked(self):
        self.seed()
        self.observe()
        silent = "C12 餐盒使用新型窄沿密封圈 SEAL-N。"
        self.ingest({**C12_FIT, "sequence": 2, "edition": 2, "part": "SEAL-N", "text": silent})
        report = self.catalog.regression(EDITOR)
        self.assertEqual(report["cases"][0]["verdict"], UNACKNOWLEDGED)
        self.assertEqual(report["blocking_count"], 1)
        with self.assertRaisesRegex(Conflict, "regression blocks"):
            self.publish_draft("silent-swap")
        # 发布失败，线上仍是旧版，仍答旧圈号。
        live = self.catalog.search(VIEWER, C12_QUERY)
        self.assertEqual(live["part"], "SEAL-S")

    def test_repointed_credential_is_blocked(self):
        self.seed()
        self.observe()
        # 同一盒型改指到另一条 fit 凭据（真改指）。
        replacement = {"id": "SE-C12-NEW", "kind": "fit", "model": "C12", "part": "SEAL-N",
                       "edition": 1, "text": "C12 餐盒改指新凭据。", "scope": "public"}
        self.withdraw(C12_FIT, 2)
        self.ingest(replacement, sequence=1)
        report = self.catalog.regression(EDITOR)
        self.assertEqual(report["cases"][0]["verdict"], REPOINTED)
        with self.assertRaisesRegex(Conflict, "regression blocks"):
            self.publish_draft("repoint")
        self.assertEqual(self.catalog.search(VIEWER, C12_QUERY)["items"][0]["id"], "SE-C12")

    def test_new_unanswered_query_is_blocked(self):
        self.seed()
        self.observe()
        # 撤回唯一 fit 凭据，新版答不出。
        self.withdraw(C12_FIT, 2)
        report = self.catalog.regression(EDITOR)
        self.assertEqual(report["cases"][0]["verdict"], UNANSWERED)
        with self.assertRaisesRegex(Conflict, "regression blocks"):
            self.publish_draft("withdraw")
        self.assertTrue(self.catalog.search(VIEWER, C12_QUERY)["items"])

    def test_unchanged_draft_passes(self):
        self.seed()
        self.observe()
        report = self.catalog.regression(EDITOR)
        self.assertEqual(report["cases"][0]["verdict"], UNCHANGED)
        self.assertEqual(report["blocking"], [])

    def test_queries_unanswered_before_release_are_not_false_blocks(self):
        self.seed()
        # 旧版就需要澄清、没有可点开首条的问法，不应在新版被误判为答不出。
        self.catalog.search(VIEWER, {"text": "C12 C20 使用这个密封圈吗"}, observe=True)
        self.observe({"text": "C20 怎么清洗交接"})
        report = self.catalog.regression(EDITOR)
        self.assertEqual(report["sampled"], 2)
        self.assertTrue(all(case["verdict"] == UNCHANGED for case in report["cases"]))
        self.assertEqual(report["blocking"], [])
        # 这样的草稿发布不会被回归拦下。
        self.publish_draft("no-false-block")

    def test_late_opened_query_after_preview_changes_signature_and_blocks_stale_publish(self):
        generation = self.seed()
        self.observe()
        preview = self.catalog.preview(EDITOR, {})
        # 预览之后才晚到的点选记录，发布时必须被认出来。
        self.observe({"text": "C20 怎么清洗交接"})
        payload = {"revision": preview["revision"], "expected_generation": generation,
                   "expected_high_water": preview["high_water"],
                   "expected_checksum": preview["checksum"],
                   "expected_preview_checksum": preview["preview_checksum"]}
        with self.assertRaisesRegex(Conflict, "Draft changed"):
            self.edit("publish", payload, "stale-preview-publish")
        # 草稿在预览后变化同样被认出。
        fresh = self.catalog.preview(EDITOR, {})
        self.ingest({**C12_FIT, "sequence": 3, "record": C12_FIT})
        with self.assertRaisesRegex(Conflict, "Draft changed"):
            self.edit("publish", {**payload, "expected_preview_checksum": fresh["preview_checksum"],
                                  "expected_high_water": fresh["high_water"],
                                  "expected_checksum": fresh["checksum"]}, "stale-draft")

    def test_regression_runs_inside_publish_even_without_checksum_guards(self):
        self.seed()
        self.observe()
        self.withdraw(C12_FIT, 2)
        # 不带任何 expected_* 守卫，回归门禁依旧生效且旧版保留。
        with self.assertRaisesRegex(Conflict, "regression blocks"):
            self.publish_draft("unguarded")
        self.assertTrue(self.catalog.search(VIEWER, C12_QUERY)["items"])

    def test_viewer_cannot_run_regression(self):
        self.seed()
        with self.assertRaises(Forbidden):
            self.catalog.regression(VIEWER)

    def test_blocking_verdicts_are_stable_contract(self):
        self.assertEqual(set(BLOCKING_VERDICTS), {REPOINTED, UNANSWERED, UNACKNOWLEDGED})
        self.assertNotIn(PART_SWAP, BLOCKING_VERDICTS)
        self.assertNotIn(UNCHANGED, BLOCKING_VERDICTS)
