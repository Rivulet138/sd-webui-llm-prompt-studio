"""Standalone LLM processing saves free-text results in the processed library."""
import ast
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import Mock

from test_queue_regressions import ROOT, StudioDB, ui_functions


class SinglePromptProcessingTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.result_db = StudioDB(Path(temporary.name) / "results.db")
        self.raw_db = StudioDB(Path(temporary.name) / "raw.db")
        self.raw_db.save_prompt("existing raw prompt")
        self.lock = threading.Lock()
        self.event = threading.Event()
        self.events = {"single": self.event}
        self.workflow = {"safety": "SFW"}
        self.connection = {"model": "original-model"}
        self.transform = Mock(return_value=("  processed prompt  ", "ok"))
        self.load_workflow = Mock(side_effect=lambda: dict(self.workflow))
        self.load_connection = Mock(side_effect=lambda: dict(self.connection))
        self.profile = Mock(return_value=("preset supplement", "ok"))
        self.api = ui_functions(
            "_inline_cache_process_prompt", "_inline_cache_process_stage",
            "_inline_cache_result_rows", "_inline_cache_stage_counts",
            "_inline_cache_stage_message", "_save_inline_processed_result",
            constants=("_CACHE_PROCESS_ACTIONS",), CACHE_PAGE_SIZE=50,
            RESULT_DB=self.result_db, DB=self.raw_db, PRESETS={"Tags": {}},
            _INLINE_CACHE_PROCESS_LOCK=self.lock,
            _PNG_BATCH_CANCEL_LOCK=threading.Lock(), _PNG_BATCH_CANCEL_EVENTS=self.events,
            _png_batch_cancel_event=lambda key: (key, self.event),
            _workflow_settings=self.load_workflow, _transform_llm_settings=self.load_connection,
            _load_system_prompt_profile=self.profile, _inline_cache_transform=self.transform,
            _safe_error=str, _canonical_action=lambda value: value,
            _resolve_preset_model=lambda preset, model: (preset, "resolved-model"),
        )

    def process(self, source="  one cat  ", action="Convert", preset="Tags", instruction="keep scene"):
        return self.api._inline_cache_process_prompt(source, action, preset, instruction, "single")

    def assert_resources_released(self):
        self.assertFalse(self.lock.locked())
        self.assertEqual(self.events, {})

    def test_blank_source_does_not_call_llm_or_save(self):
        for source in (None, "", " \n\t "):
            with self.subTest(source=source):
                result = list(self.process(source=source))
                self.assertEqual(result, [("", "请输入待处理 Prompt。")])
        self.transform.assert_not_called()
        self.assertEqual(self.result_db.count_prompts(), 0)

    def test_invalid_action_or_preset_does_not_call_llm(self):
        self.assertEqual(list(self.process(action="unknown")), [("", "请选择有效的处理操作。")])
        self.assertEqual(list(self.process(preset="unknown")), [("", "请选择有效的目标模型预设。")])
        self.transform.assert_not_called()
        self.assertEqual(self.result_db.count_prompts(), 0)

    def test_success_saves_result_with_input_provenance_and_target_metadata(self):
        output = list(self.process())
        self.assertEqual(output[-1][0], "processed prompt")
        self.assertIn("已存入处理结果库", output[-1][1])
        self.transform.assert_called_once()
        self.assertEqual(self.transform.call_args.args[:5],
                         ("one cat", "Convert", "Tags", "resolved-model", "keep scene"))
        record = self.result_db.list_prompts()[0]
        self.assertEqual(record["prompt"], "processed prompt")
        self.assertEqual((record["output_mode"], record["base_model"]), ("Tags", "resolved-model"))
        self.assertEqual(record["source_kind"], "inline_processed")
        self.assertIn(":input:", record["source_ref"])
        self.assertEqual(record["tags"], "")
        self.assertEqual(self.raw_db.list_prompts()[0]["prompt"], "existing raw prompt")
        self.assertEqual(self.raw_db.count_prompts(), 1)
        self.assert_resources_released()

    def test_all_supported_actions_are_forwarded(self):
        for action in ("Convert", "ConvertThenPolish", "ConvertThenExpand", "Polish", "Expand"):
            with self.subTest(action=action):
                list(self.process(action=action))
                self.assertEqual(self.transform.call_args.args[1], action)
        self.assertEqual(self.result_db.count_prompts(), 5)

    def test_settings_are_frozen_before_progress_yield(self):
        stream = self.process()
        self.assertIn("即将请求 LLM", next(stream)[1])
        self.workflow["safety"] = "changed"
        self.connection["model"] = "changed"
        list(stream)
        self.assertEqual(self.transform.call_args.kwargs, {
            "workflow_settings": {"safety": "SFW"},
            "connection_settings": {"model": "original-model"},
            "system_override": "preset supplement",
        })
        self.load_workflow.assert_called_once_with()
        self.load_connection.assert_called_once_with()
        self.profile.assert_called_once_with("Tags", "resolved-model")

    def test_empty_llm_response_surfaces_reason_without_saving(self):
        self.transform.return_value = (" \n", "empty response")
        result = list(self.process())[-1]
        self.assertEqual(result[0], "")
        self.assertIn("empty response", result[1])
        self.assertEqual(self.result_db.count_prompts(), 0)
        self.assert_resources_released()

    def test_llm_exception_surfaces_reason_without_saving(self):
        self.transform.side_effect = RuntimeError("connection failed")
        result = list(self.process())[-1]
        self.assertEqual(result[0], "")
        self.assertIn("connection failed", result[1])
        self.assertEqual(self.result_db.count_prompts(), 0)
        self.assert_resources_released()

    def test_cancel_before_request_prevents_call_and_save(self):
        stream = self.process()
        next(stream)
        self.event.set()
        result = list(stream)[-1]
        self.assertIn("取消", result[1])
        self.transform.assert_not_called()
        self.assertEqual(self.result_db.count_prompts(), 0)
        self.assert_resources_released()

    def test_cancel_during_request_discards_late_response(self):
        def late_response(*args, **kwargs):
            self.event.set()
            return "late prompt", "ok"

        self.transform.side_effect = late_response
        result = list(self.process())[-1]
        self.assertEqual(result[0], "")
        self.assertIn("取消", result[1])
        self.assertEqual(self.result_db.count_prompts(), 0)
        self.assert_resources_released()

    def test_busy_cache_processor_does_not_call_llm(self):
        self.lock.acquire()
        try:
            result = list(self.process())
            self.assertTrue(self.lock.locked())
        finally:
            self.lock.release()
        self.assertEqual(len(result), 1)
        self.assertIn("运行中", result[0][1])
        self.transform.assert_not_called()
        self.assertEqual(self.result_db.count_prompts(), 0)

    def test_closing_progress_stream_releases_shared_resources(self):
        stream = self.process()
        next(stream)
        self.assertTrue(self.lock.locked())
        stream.close()
        self.assert_resources_released()
        self.transform.assert_not_called()

    def test_ui_places_single_processing_controls_in_cache_accordion(self):
        source = (ROOT / "scripts/prompt_studio_ui.py").read_text(encoding="utf-8")
        panel = next(node for node in ast.parse(source).body
                     if isinstance(node, ast.FunctionDef) and node.name == "_create_inline_cache_panel")
        section = ast.get_source_segment(source, panel)
        self.assertIn('with gr.Accordion("缓存处理"', section)
        for suffix in ("source", "action", "model_preset", "instruction", "run", "cancel", "result", "status"):
            self.assertIn('elem_id=f"{prefix}_single_' + suffix + '"', section)
        self.assertNotIn("generation_processing", source)


if __name__ == "__main__":
    unittest.main()
