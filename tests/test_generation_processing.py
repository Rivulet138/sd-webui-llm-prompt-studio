"""Generation destinations stay independent from standalone LLM processing."""
import random
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

from test_queue_regressions import StudioDB, ui_functions


class GenerationProcessingTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.raw_db = StudioDB(Path(temporary.name) / "raw.db")
        self.result_db = StudioDB(Path(temporary.name) / "processed.db")
        self.cancel = threading.Event()
        self.generate = Mock(return_value=("A girl reads by a window.", "system", "完成"))
        self.transform = Mock(return_value=("1girl, reading, by_window", "完成"))
        self.enqueue = Mock(return_value={
            "batch_id": "render-batch", "status": "完成", "counts": {"completed": 1},
        })

        def batch_output(status, table, choices, issues, selected=None, result_rows=None):
            return (status, table, choices, {}, {}, list(issues),
                    {"value": [list(row) for row in result_rows]} if result_rows is not None else {})

        self.api = ui_functions(
            "_batch_generate", "_studio_result_stream", "_studio_continuous_result_stream",
            DB=self.raw_db, RESULT_DB=self.result_db, random=random,
            _generate=self.generate, _inline_cache_transform=self.transform,
            _resolve_preset_model=lambda preset, model: (preset, model),
            _normalize_generation_count=lambda value: int(value),
            _build_inspiration_sources=lambda *args: (["reading by a window"], {}),
            _parse_batch_sources=lambda source: ([source] if source else [], {}),
            _independent_batch_directive=lambda *args, **kwargs: "one image",
            _diversity_settings=lambda: {"recipe_enabled": False},
            _filtered_cache_updates=lambda *args: ({}, {}),
            _BATCH_CANCEL=self.cancel, _BATCH_LOCK=threading.Lock(),
            _BATCH_CONTROL_LOCK=threading.Lock(), _BATCH_CONTEXT=SimpleNamespace(),
            _BATCH_ACTIVE_TASK_ID="", _batch_output=batch_output,
            _safe_error=str, gr=SimpleNamespace(update=lambda **kwargs: kwargs),
            _enqueue_server_queue=self.enqueue, _parse_generation_settings=lambda settings: settings,
            _server_queue_html=lambda snapshot: "render log",
        )
        self.options = {
            "source_text": "reading by a window", "skip_existing": False, "skip_failed": False,
            "preset": "Krea 2 Natural", "system_override": "", "base_model": "Krea 2",
            "safety": "SFW", "nsfw_injection": "", "user_instruction": "",
            "provider": "fake", "endpoint": "local", "model": "fake", "api_key": "",
            "temperature": 1, "timeout": 30, "max_tokens": 1024, "send_temperature": True,
            "remove_bad": False, "remove_terms": "", "shuffle": False, "spaces": False,
            "max_tags": 0, "structured_mode": "Plain Prompt", "region_count": 1,
            "generation_count": 1,
        }

    def run_batch(self, **changes):
        return list(self.api._batch_generate(**{**self.options, **changes}))

    def test_default_generation_stores_original_prompt_only(self):
        outputs = self.run_batch()
        self.assertEqual(self.raw_db.count_prompts(), 1)
        self.assertEqual(self.result_db.count_prompts(), 0)
        self.transform.assert_not_called()
        self.assertEqual(outputs[-1][6]["value"][0][2], "A girl reads by a window.")

    def test_processed_destination_stores_generated_prompt_in_result_library(self):
        outputs = self.run_batch(destination="processed_cache")
        self.assertEqual(self.raw_db.count_prompts(), 0)
        self.assertEqual(self.result_db.count_prompts(), 1)
        self.assertEqual(self.result_db.list_prompts()[0]["prompt"], "A girl reads by a window.")
        self.transform.assert_not_called()
        self.assertEqual(outputs[-1][6]["value"][0][2], "A girl reads by a window.")

    def test_processed_destination_retains_generation_format_and_model(self):
        self.run_batch(destination="processed_cache")
        record = self.result_db.list_prompts()[0]
        self.assertEqual((record["output_mode"], record["base_model"]), ("Krea 2 Natural", "Krea 2"))
        self.assertEqual(record["tags"], "reading by a window")

    def test_raw_cached_source_does_not_skip_missing_processed_destination(self):
        self.raw_db.save_prompt("old raw", output_mode="Krea 2 Natural", base_model="Krea 2",
                                tags="reading by a window")
        self.run_batch(skip_existing=True, destination="processed_cache")
        self.generate.assert_called_once()
        self.transform.assert_not_called()
        self.assertEqual(self.result_db.count_prompts(), 1)

    def test_processed_destination_checks_its_own_library_for_cached_sources(self):
        self.result_db.save_prompt("existing result", output_mode="Krea 2 Natural", base_model="Krea 2",
                                   tags="reading by a window")
        outputs = self.run_batch(skip_existing=True, destination="processed_cache")
        self.generate.assert_not_called()
        self.assertIn("跳过 1", outputs[-1][0])
        self.assertEqual(self.result_db.count_prompts(), 1)

    def test_finite_queue_receives_generated_prompt(self):
        generator = self.api._batch_generate(**self.options, destination="queue")
        outputs = list(self.api._studio_result_stream(generator, "queue", {}, threading.Event()))
        self.assertEqual(self.enqueue.call_args.args[0]["requests"], ["A girl reads by a window."])
        self.assertEqual(outputs[-1][7], "A girl reads by a window.")
        self.transform.assert_not_called()
        self.assertEqual(self.raw_db.count_prompts(), 1)

    def test_continuous_queue_submits_generated_prompt_once(self):
        generator = self.api._batch_generate(**self.options, destination="queue")
        outputs = list(self.api._studio_continuous_result_stream(generator, "queue", {}, threading.Event()))
        self.enqueue.assert_called_once()
        self.assertEqual(self.enqueue.call_args.args[0]["requests"], ["A girl reads by a window."])
        self.assertEqual(outputs[-1][7], "A girl reads by a window.")

    def test_failed_generation_is_never_queued_or_saved(self):
        self.generate.side_effect = ValueError("generation failed")
        generator = self.api._batch_generate(**self.options, destination="queue")
        list(self.api._studio_result_stream(generator, "queue", {}, threading.Event()))
        self.enqueue.assert_not_called()
        self.assertEqual(self.raw_db.count_prompts(), 0)
        self.assertEqual(self.result_db.count_prompts(), 0)

    def test_cancelled_generation_discards_late_result(self):
        def cancel_generation(*args, **kwargs):
            self.cancel.set()
            return "late prompt", "system", "completed"

        self.generate.side_effect = cancel_generation
        outputs = self.run_batch(destination="processed_cache")
        self.assertIn("取消", outputs[-1][0])
        self.assertEqual(self.result_db.count_prompts(), 0)
        self.assertEqual(self.raw_db.count_prompts(), 0)

    def test_infinite_processed_destination_stops_without_another_request(self):
        options = {**self.options, "generation_count": 0}
        generator = self.api._batch_generate(**options, destination="processed_cache")
        first = next(generator)
        self.assertEqual(first[6]["value"][0][2], "A girl reads by a window.")
        self.cancel.set()
        remaining = list(generator)
        self.assertIn("取消", remaining[-1][0])
        self.generate.assert_called_once()
        self.transform.assert_not_called()
        self.assertEqual(self.result_db.count_prompts(), 1)
        self.assertFalse(self.api._batch_generate.__globals__["_BATCH_LOCK"].locked())


class StudioGenerationEntryTests(unittest.TestCase):
    def setUp(self):
        self.batch = Mock(return_value=iter(()))
        self.run = Mock(return_value=iter(()))
        self.template = Mock(return_value="request with selected template")
        self.connection = Mock(return_value={"temperature": 0.0, "max_tokens": 0})
        self.profile = Mock(return_value=("Anima supplement", ""))
        self.api = ui_functions(
            "_studio_generate", constants=("_CACHE_PROCESS_ACTIONS",),
            _batch_generate=self.batch, _studio_run=self.run,
            _request_with_template=self.template,
            _template_request=lambda name: "selected template" if name else "",
            _normalize_generation_count=lambda value: int(value),
            _coerce_bool=bool, _canonical_action=lambda value: value,
            _resolve_preset_model=lambda preset, model: ("Anima Tags", "Anima"),
            PRESETS={"Anima Tags": {}},
            _load_system_prompt_profile=self.profile,
            _workflow_settings=lambda: {"safety": "NSFW", "remove_bad": False},
            _transform_llm_settings=self.connection,
        )
        self.options = {
            "request": "read by a window", "destination": "cache",
            "generation_settings": {}, "task_id": "task-one", "source_text": "",
            "skip_existing": False, "skip_failed": False,
            "preset": "Krea 2 Natural", "system_override": "", "base_model": "Krea 2",
            "safety": "SFW", "nsfw_injection": "", "user_instruction": "",
            "provider": "fake", "endpoint": "local", "model": "fake", "api_key": "",
            "temperature": 1, "timeout": 30, "max_tokens": 1024, "send_temperature": True,
            "remove_bad": True, "remove_terms": "watermark", "shuffle": False,
            "spaces": True, "max_tags": 10, "structured_mode": "Plain Prompt", "region_count": 1,
        }

    def invoke(self, **changes):
        return list(self.api._studio_generate(**{**self.options, **changes}))

    def test_generation_requires_no_transform_configuration(self):
        self.invoke()
        self.connection.assert_not_called()
        self.profile.assert_not_called()
        self.assertNotIn("processing", self.batch.call_args.kwargs)

    def test_processed_destination_is_forwarded_to_batch_generation(self):
        self.invoke(destination="processed_cache")
        self.assertEqual(self.batch.call_args.kwargs["destination"], "processed_cache")
        self.assertEqual(self.run.call_args.args[1], "processed_cache")

    def test_enabled_template_is_applied_before_generation(self):
        self.invoke(template_name="general", template_enabled=True)
        self.template.assert_called_once_with("read by a window", "general", True)
        self.assertEqual(self.batch.call_args.kwargs["shared_request"], "request with selected template")

    def test_invalid_destination_fails_before_starting_generation(self):
        with self.assertRaises(ValueError):
            self.invoke(destination="invalid")
        self.batch.assert_not_called()
        self.run.assert_not_called()


if __name__ == "__main__":
    unittest.main()
