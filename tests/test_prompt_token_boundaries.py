"""Regression tests for technical-token order and scene clause boundaries."""

import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from prompt_studio_core import (
    CredentialStore, StudioDB, compile_prompt_constraints, process_tags, prompt_constraint_conflicts,
    split_prompt_tags,
)


class TechnicalTokenBoundaryTests(unittest.TestCase):
    def test_mixed_tokens_follow_source_order_and_keep_original_spelling(self):
        source = (
            "first_trigger, <lyco:Lyco_3:0.7>, second_2\uff0c"
            "<lora:Style_42:0.8>, <hypernet:Net_7:0.4>, first_trigger"
        )
        self.assertEqual(compile_prompt_constraints(source)["technical_tokens"], [
            "<lyco:Lyco_3:0.7>", "<lora:Style_42:0.8>",
            "<hypernet:Net_7:0.4>",
        ])

    def test_token_only_inside_loader_tag_is_not_a_separate_trigger(self):
        source = "<lora:some_trigger_1:0.8>, independent_2"
        self.assertEqual(compile_prompt_constraints(source)["technical_tokens"],
                         ["<lora:some_trigger_1:0.8>"])

    def test_comma_separates_negation_from_later_scene_marker(self):
        for source in ("no indoor scene, indoor", "no indoor scene\uff0cindoor",
                       "\u4e0d\u8981\u5ba4\u5185\u573a\u666f,\u5ba4\u5185",
                       "\u4e0d\u8981\u5ba4\u5185\u573a\u666f\uff0c\u5ba4\u5185"):
            with self.subTest(source=source):
                constraints = compile_prompt_constraints(source)
                self.assertTrue(constraints["scene"]["indoor"])
                self.assertTrue(constraints["forbidden_scene"]["indoor"])
                self.assertIn("required/forbidden:indoor", prompt_constraint_conflicts(source))

    def test_negation_remains_local_within_a_single_clause(self):
        for source in ("no indoor scene", "avoid indoor", "\u4e0d\u8981\u5ba4\u5185\u573a\u666f", "\u7981\u6b62\u5ba4\u5185"):
            with self.subTest(source=source):
                constraints = compile_prompt_constraints(source)
                self.assertFalse(constraints["scene"]["indoor"])
                self.assertTrue(constraints["forbidden_scene"]["indoor"])

    def test_comma_keeps_independent_scene_markers(self):
        for source in ("indoor, night", "indoor\uff0cnight", "\u5ba4\u5185,\u591c\u665a", "\u5ba4\u5185\uff0c\u591c\u665a"):
            with self.subTest(source=source):
                constraints = compile_prompt_constraints(source)
                self.assertTrue(constraints["scene"]["indoor"])
                self.assertTrue(constraints["scene"]["night"])
                self.assertFalse(prompt_constraint_conflicts(source))

    def test_negation_applies_to_coordinated_scenes_in_one_clause(self):
        for source in ("no indoor or outdoor", "\u4e0d\u8981\u5ba4\u5185\u6216\u5ba4\u5916"):
            with self.subTest(source=source):
                constraints = compile_prompt_constraints(source)
                self.assertTrue(constraints["forbidden_scene"]["indoor"])
                self.assertTrue(constraints["forbidden_scene"]["outdoor"])
                self.assertFalse(constraints["scene"]["indoor"])
                self.assertFalse(constraints["scene"]["outdoor"])


class ProcessTagsBoundaryTests(unittest.TestCase):
    def test_plain_tag_cleanup_keeps_existing_behavior(self):
        self.assertEqual(process_tags(
            " Red_Hair, red hair, watermark, blue_eyes, cat, dog ",
            remove_terms="blue_*, dog", underscores_to_spaces=True, max_tags=1,
        ), "Red Hair")
        self.assertEqual(process_tags("watermark, cat", remove_bad=False), "watermark, cat")

    def test_nested_groups_count_as_single_tags(self):
        for group in (
            "(red_hair, blue_eyes:1.2)",
            "[red_hair, (blue_eyes, smile:1.1)]",
            "<custom:red_hair, [blue_eyes, (smile, blush:1.1)]>",
        ):
            with self.subTest(group=group):
                self.assertEqual(process_tags(group + ", outdoors", max_tags=1), group)

    def test_removal_and_deduplication_do_not_fragment_groups(self):
        group = "(red_hair, watermark, blue_eyes:1.2)"
        self.assertEqual(process_tags(
            group + ", red_hair, watermark, " + group,
            remove_terms="red_hair, blue_*",
        ), group)

    def test_remove_terms_can_match_a_complete_group(self):
        self.assertEqual(process_tags(
            "(red_hair, blue_eyes:1.2), outdoors",
            remove_terms="(red_hair, blue_eyes:1.2)",
        ), "outdoors")

    def test_shuffle_moves_whole_groups(self):
        source = "(red_hair, blue_eyes:1.2), [smile, blush], outdoors"
        with patch("prompt_studio_core.random.SystemRandom.shuffle",
                   lambda self, items: items.reverse()):
            self.assertEqual(process_tags(source, shuffle=True),
                             "outdoors, [smile, blush], (red_hair, blue_eyes:1.2)")

    def test_escaped_delimiters_are_preserved(self):
        for entry in (
            r"red\,blue",
            r"literal\(tag\)",
            r"literal\[tag\]",
            r"literal\<tag\>",
            r"(red\), blue:1.2)",
            r"[red\], blue]",
            r"<custom:red\>, blue>",
        ):
            with self.subTest(entry=entry):
                self.assertEqual(process_tags(entry + ", outdoors", max_tags=1), entry)
        self.assertEqual(process_tags(r"literal\\, outdoors", max_tags=1), r"literal\\")
        self.assertEqual(split_prompt_tags(r"(red\), blue:1.2), outdoors"),
                         [r"(red\), blue:1.2)", "outdoors"])

    def test_loader_behavior_is_preserved_with_weighted_groups(self):
        loader = "<lora:My_Style,Variant:0.8>"
        self.assertEqual(process_tags(
            loader + "(red_hair, blue_eyes:1.2), outdoors",
            underscores_to_spaces=True, max_tags=1,
        ), loader + ", (red hair, blue eyes:1.2)")


class ServerQueuePendingTests(unittest.TestCase):
    def test_pending_query_tracks_unclaimed_jobs(self):
        with tempfile.TemporaryDirectory() as directory:
            database = StudioDB(Path(directory) / "queue.db")
            self.assertFalse(database.has_pending_server_queue_jobs())
            database.enqueue_server_queue("batch", [
                {"id": "job-1", "request": "first prompt"},
                {"id": "job-2", "request": "second prompt"},
            ])
            self.assertTrue(database.has_pending_server_queue_jobs())
            database.claim_server_queue_job()
            self.assertTrue(database.has_pending_server_queue_jobs())
            database.claim_server_queue_job()
            self.assertFalse(database.has_pending_server_queue_jobs())


class CredentialStoreSafetyTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.path = Path(self.temporary.name) / "credentials.json"
        self.store = CredentialStore(self.path)

    def test_missing_store_loads_empty_and_services_remain_isolated(self):
        self.assertEqual(self.store.load(), {})
        self.assertTrue(self.store.save("Provider A", "https://a.example/v1/", " key-a "))
        self.assertTrue(self.store.save("Provider B", "https://a.example/v1", "key-b"))
        self.assertEqual(self.store.resolve("", "Provider A", "https://a.example/v1"), "key-a")
        self.assertEqual(self.store.resolve("", "Provider B", "https://a.example/v1/"), "key-b")
        self.assertFalse(self.store.clear("Provider A", "https://a.example/v2"))
        self.assertTrue(self.store.clear("Provider A", "https://a.example/v1"))
        self.assertEqual(self.store.resolve("", "Provider A", "https://a.example/v1"), "")
        self.assertEqual(self.store.resolve("", "Provider B", "https://a.example/v1"), "key-b")

    def test_corrupt_or_non_object_json_is_preserved_and_blocks_save(self):
        for original in ("{broken", '[{"provider":"one"}]', "null", "false"):
            with self.subTest(original=original):
                self.path.write_text(original, encoding="utf-8")
                with self.assertRaisesRegex(ValueError, "Credential store"):
                    self.store.save("Provider", "https://example.test", "new-key")
                self.assertEqual(self.path.read_text(encoding="utf-8"), original)

    def test_other_read_errors_are_clear_and_block_save(self):
        original = '{"version": 2, "credentials": {}}'
        self.path.write_text(original, encoding="utf-8")
        with patch.object(Path, "read_text", autospec=True,
                          side_effect=PermissionError("access denied")):
            with self.assertRaisesRegex(RuntimeError, "Unable to read credential store"):
                self.store.save("Provider", "https://example.test", "new-key")
        self.assertEqual(self.path.read_text(encoding="utf-8"), original)

    def test_invalid_utf8_is_a_clear_read_error_and_is_preserved(self):
        original = b"\xff\xfe"
        self.path.write_bytes(original)
        with self.assertRaisesRegex(RuntimeError, "Unable to read credential store"):
            self.store.save("Provider", "https://example.test", "new-key")
        self.assertEqual(self.path.read_bytes(), original)


if __name__ == "__main__":
    unittest.main()
