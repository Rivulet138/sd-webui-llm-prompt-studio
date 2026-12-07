"""Fixed prompt text survives cache and direct image queue persistence."""
import tempfile
import unittest
from pathlib import Path

from test_queue_regressions import StudioDB


class FixedPromptStorageTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.db = StudioDB(Path(temporary.name) / "fixed.db")
        self.prompt = "  <lora:character:0.75>, (blue_eyes:1.2), standing\n\t"

    def test_batch_save_preserves_exact_text_when_enabled(self):
        saved = self.db.save_prompts_batch(
            [{"prompt": self.prompt}], preserve_prompt_text=True,
        )
        self.assertEqual(saved["inserted"], 1)
        self.assertEqual(self.db.list_prompts()[0]["prompt"], self.prompt)

    def test_batch_save_trims_text_by_default(self):
        self.db.save_prompts_batch([{"prompt": self.prompt}])
        self.assertEqual(self.db.list_prompts()[0]["prompt"], self.prompt.strip())

    def test_batch_save_rejects_whitespace_only_when_preserving_text(self):
        saved = self.db.save_prompts_batch(
            [{"prompt": " \n\t"}], preserve_prompt_text=True,
        )
        self.assertEqual(saved["inserted"], 0)
        self.assertEqual(self.db.count_prompts(), 0)

    def test_direct_queue_preserves_exact_text_through_claim(self):
        self.db.enqueue_server_queue("direct", [{
            "request": self.prompt, "target": "txt2img",
            "config": {"direct_prompt": True},
        }])
        self.assertEqual(self.db.list_server_queue("direct")[0]["request"], self.prompt)
        self.assertEqual(self.db.claim_server_queue_job()["request"], self.prompt)

    def test_generation_queue_trims_requests_by_default(self):
        self.db.enqueue_server_queue("generation", [{"request": self.prompt}])
        self.assertEqual(self.db.claim_server_queue_job()["request"], self.prompt.strip())

    def test_direct_queue_rejects_whitespace_only(self):
        inserted = self.db.enqueue_server_queue("empty", [{
            "request": " \n\t", "config": {"direct_prompt": True},
        }])
        self.assertEqual(inserted, 0)
        self.assertEqual(self.db.list_server_queue("empty"), [])


if __name__ == "__main__":
    unittest.main()
