"""Cache callbacks tested without loading Forge or touching the user database."""
import ast
from pathlib import Path
from types import SimpleNamespace
import tempfile
import threading
import unittest
import uuid
from unittest.mock import Mock

from test_queue_regressions import ROOT, StudioDB, ui_functions
from prompt_studio_core import build_user_message, normalize_sampling
from prompt_studio_generation import run_llm_generation

GR = SimpleNamespace(update=lambda **kwargs: kwargs)


class ProcessedResultTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db = StudioDB(Path(self.tmp.name) / "results.db")
        self.ids = [self.db.save_prompt(p) for p in ("cat red", "cat blue", "dog green")]
        self.api = ui_functions("_prompt_preview", "_processed_result_records", "_processed_result_choices", "_processed_result_rows",
                                "_processed_result_view", "_processed_result_manage", "_selected_values",
                                RESULT_DB=self.db, gr=GR, _safe_error=str, CACHE_PAGE_SIZE=50)

    def manage(self, action, selected=(), query="", scope="selected", **kwargs):
        return self.api._processed_result_manage(action, kwargs.get("operation", "append"),
            kwargs.get("find", ""), kwargs.get("value", ", detailed"), list(selected), query, scope)

    def test_delete_selected_only_and_refresh_outputs(self):
        result = self.manage("delete", [str(self.ids[0])])
        self.assertEqual(len(result), 5)
        self.assertIsNone(self.db.get_prompt(self.ids[0]))
        self.assertIsNotNone(self.db.get_prompt(self.ids[1]))
        self.assertEqual(len(result[0]["value"]), 2)
        self.assertEqual(result[1]["value"], [])
        self.assertIn("1", result[2])

    def test_delete_filtered_does_not_touch_other_records(self):
        self.manage("delete", query="cat", scope="filtered")
        self.assertEqual([r["id"] for r in self.db.list_prompts(limit=None)], [self.ids[2]])
        self.assertEqual(self.db.undo_last_delete(), 2)

    def test_empty_selection_never_means_all(self):
        for action in ("edit", "delete"):
            with self.subTest(action=action):
                result = self.manage(action)
                self.assertEqual(len(self.db.list_prompts(limit=None)), 3)
                self.assertIn("选择", result[2])

    def test_selected_ids_respect_current_filter(self):
        self.manage("delete", [str(self.ids[2])], query="cat")
        self.assertEqual(len(self.db.list_prompts(limit=None)), 3)

    def test_edit_selected_and_filtered(self):
        self.manage("edit", [str(self.ids[0])], value=", selected")
        self.assertEqual(self.db.get_prompt(self.ids[0])["prompt"], "cat red, selected")
        self.assertEqual(self.db.get_prompt(self.ids[1])["prompt"], "cat blue")
        self.manage("edit", query="cat", scope="filtered", operation="replace", find="cat", value="kitten")
        self.assertTrue(self.db.get_prompt(self.ids[1])["prompt"].startswith("kitten"))
        self.assertEqual(self.db.get_prompt(self.ids[2])["prompt"], "dog green")

    def test_invalid_edit_does_not_blank_prompts(self):
        self.manage("edit", [str(self.ids[0])], operation="set", value="")
        self.assertEqual(self.db.get_prompt(self.ids[0])["prompt"], "cat red")

    def test_filtered_delete_includes_records_beyond_the_visible_page(self):
        for i in range(1002):
            self.db.save_prompt(f"extra result {i}")
        self.manage("delete", query="extra result", scope="filtered")
        self.assertEqual(len(self.db.list_prompts(limit=None)), 3)


class CacheEditOperationTests(unittest.TestCase):
    def test_both_edit_controls_submit_backend_values(self):
        try:
            import gradio as gr
        except ImportError:
            self.skipTest("Run with the Forge Python environment for real Gradio validation")
        from fastapi.testclient import TestClient
        from gradio.routes import App

        source = ROOT / "scripts/prompt_studio_ui.py"
        tree = ast.parse(source.read_text(encoding="utf-8"))
        names = {"CACHE_EDIT_CHOICES", "edit_operation", "processed_result_manage_operation"}
        definitions = [
            node for node in ast.walk(tree)
            if isinstance(node, ast.Assign) and len(node.targets) == 1 and getattr(node.targets[0], "id", None) in names
        ]
        self.assertEqual(len(definitions), len(names))
        definitions.sort(key=lambda node: node.lineno)
        ns = {"gr": gr}
        with gr.Blocks(analytics_enabled=False) as demo:
            exec(compile(ast.Module(body=definitions, type_ignores=[]), str(source), "exec"), ns)  # noqa: S102
            for name in names - {"CACHE_EDIT_CHOICES"}:
                gr.Button().click(lambda value: value, ns[name], gr.Textbox(), api_name=name, queue=False)

        with TestClient(App.create_app(demo)) as client:
            for name in names - {"CACHE_EDIT_CHOICES"}:
                with self.subTest(name=name):
                    control = ns[name]
                    self.assertEqual(control.value, "replace")
                    self.assertEqual([value for _, value in control.choices], ["replace", "append", "prepend", "set"])
                    for _, value in control.choices:
                        response = client.post(f"/gradio_api/run/{name}", json={"data": [value]})
                        self.assertEqual(response.status_code, 200)
                        self.assertEqual(response.json()["data"], [value])

    def test_cache_edit_accepts_backend_operation_values(self):
        for operation, find, value, expected in (
            ("replace", "cat", "fox", "one fox"),
            ("append", "", ", blue", "one cat, blue"),
            ("prepend", "", "blue, ", "blue, one cat"),
            ("set", "", "one fox", "one fox"),
        ):
            with self.subTest(operation=operation), tempfile.TemporaryDirectory() as folder:
                db = StudioDB(Path(folder) / "cache.db")
                ident = db.save_prompt("one cat")
                api = ui_functions(
                    "_apply_cache_edit", DB=db, gr=GR,
                    _cache_records=lambda *args, db=db: db.list_prompts(),
                    _filtered_cache_updates=lambda *args: ({}, []),
                )
                status, *_ = api._apply_cache_edit(operation, find, value, "", "全部", "全部")
                self.assertIn("已批量修改 1 条", status)
                self.assertEqual(db.get_prompt(ident)["prompt"], expected)


class CacheProcessApiTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.cache_db = StudioDB(Path(self.tmp.name) / "cache.db")
        self.result_db = StudioDB(Path(self.tmp.name) / "processed.db")
        self.cache_ids = [self.cache_db.save_prompt(prompt) for prompt in ("raw cat", "raw dog")]
        self.processed_ids = [self.result_db.save_prompt("old bird")]
        self.calls = []
        self.connection = {"model": "saved-transform-model"}
        self.load_connection = Mock(side_effect=lambda: dict(self.connection))
        self.load_profile = Mock(return_value=("saved supplement", "ok"))
        self.api = ui_functions(
            "_cache_process_records", "_save_inline_processed_result", "_api_cache_process",
            constants=("_CACHE_PROCESS_SOURCES", "_CACHE_PROCESS_SCOPES", "_CACHE_PROCESS_ACTIONS"),
            DB=self.cache_db, RESULT_DB=self.result_db, uuid=uuid, _safe_error=str,
            _INLINE_CACHE_PROCESS_LOCK=threading.Lock(),
            _canonical_action=lambda value: value, _canonical_preset=lambda value: value,
            _canonical_base_model=lambda value: value,
            _workflow_settings=lambda: {"preset": "Krea 2", "base_model": "Auto"},
            _transform_llm_settings=self.load_connection,
            _load_system_prompt_profile=self.load_profile,
            _resolve_preset_model=lambda preset, model: (preset, model),
            PRESETS={"Krea 2"}, MODEL_PRESET_GUIDANCE={"Auto": ""},
            _inline_cache_transform=self.transform,
            _independent_batch_directive=lambda position, recipe=None: f"variation-{position}",
        )

    def transform(self, source, action, preset, base_model, instruction, cancel_event, **settings):
        self.calls.append((source, action, preset, base_model, instruction))
        if source == "raw dog":
            raise RuntimeError("simulated failure")
        return f"{action}: {source}", "ok"

    def test_default_processes_both_cache_databases_and_returns_prompt(self):
        result = self.api._api_cache_process({})
        self.assertEqual(result["total"], 3)
        self.assertEqual(result["processed"], 2)
        self.assertEqual(result["failed"], 1)
        self.assertEqual(result["prompts"], ["ConvertThenPolish: raw cat", "ConvertThenPolish: old bird"])
        self.assertEqual(result["prompt"], "ConvertThenPolish: raw cat\n\nConvertThenPolish: old bird")
        self.assertEqual(result["results"][0]["source"], "cache")
        self.assertEqual(result["results"][1]["source"], "processed_cache")
        self.assertEqual(len(self.result_db.list_prompts(limit=None)), 3)
        self.assertEqual(self.cache_db.get_prompt(self.cache_ids[0])["prompt"], "raw cat")
        self.assertEqual(self.cache_db.get_prompt(self.cache_ids[1])["prompt"], "raw dog")
        self.assertEqual(self.calls[0][1], "ConvertThenPolish")
        self.load_connection.assert_called_once()
        self.load_profile.assert_called_once_with("Krea 2", "Auto")

    def test_api_processes_more_than_500_records_without_a_limit(self):
        records = [{"id": ident, "prompt": f"cat {ident}", "_cache_source": "cache"}
                   for ident in range(1, 502)]
        self.api._api_cache_process.__globals__["_cache_process_records"] = Mock(return_value=records)
        self.api._api_cache_process.__globals__["_save_inline_processed_result"] = Mock(return_value=1)
        result = self.api._api_cache_process({})
        self.assertEqual(result["total"], 501)
        self.assertEqual(result["processed"], 501)
        self.assertEqual(result["failed"], 0)
        self.assertEqual(len(result["prompts"]), 501)

    def test_api_freezes_settings_for_the_whole_request(self):
        snapshots = []

        def transform(*args, **settings):
            snapshots.append(settings)
            self.connection["model"] = "changed-model"
            return "processed", "ok"

        self.api._api_cache_process.__globals__["_inline_cache_transform"] = transform
        self.api._api_cache_process({})
        self.load_connection.assert_called_once()
        self.assertEqual(len(snapshots), 3)
        for settings in snapshots:
            self.assertEqual(settings["connection_settings"]["model"], "saved-transform-model")
            self.assertEqual(settings["system_override"], "saved supplement")

    def test_api_expand_batch_gets_variation_directions_without_history_state(self):
        records = [
            {"id": 1, "prompt": "same character", "_cache_source": "cache"},
            {"id": 2, "prompt": "same character", "_cache_source": "cache"},
        ]
        self.api._api_cache_process.__globals__["_cache_process_records"] = Mock(return_value=records)
        transform_calls = []

        def transform(*args, **settings):
            transform_calls.append(settings)
            return f"expanded {len(transform_calls)}", "ok"

        self.api._api_cache_process.__globals__["_inline_cache_transform"] = transform
        self.api._api_cache_process({"action": "Expand"})
        self.assertEqual(
            [call["batch_directive"] for call in transform_calls],
            ["variation-1", "variation-2"],
        )

    def test_selected_scope_only_processes_requested_source_record(self):
        result = self.api._api_cache_process({
            "source": "cache", "scope": "selected", "record_ids": [self.cache_ids[0]],
            "action": "Polish", "preset": "Krea 2", "base_model": "Auto",
        })
        self.assertEqual(result["total"], 1)
        self.assertEqual(result["processed"], 1)
        self.assertEqual(result["prompts"], ["Polish: raw cat"])
        self.assertEqual(self.calls[-1][1], "Polish")

    def test_invalid_scope_and_empty_selection_are_rejected(self):
        with self.assertRaises(ValueError):
            self.api._api_cache_process({"source": "unknown"})
        with self.assertRaises(ValueError):
            self.api._api_cache_process({"scope": "selected", "record_ids": []})
        with self.assertRaises(ValueError):
            self.api._api_cache_process({"action": "unknown"})


class CacheInferenceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db = StudioDB(Path(self.tmp.name) / "settings.db")
        self.base = dict(provider="OpenAI Compatible", endpoint="http://localhost/v1", model="test-model", temperature=1.7,
                         top_p=0.99, top_k=80, timeout=250, max_tokens=5000, retry_count=4, thinking_enabled=True,
                         thinking_budget=4000, reasoning_effort="high", send_temperature=False,
                         fallback_provider="Other", fallback_endpoint="http://localhost/other", fallback_model="other")
        self.llm = Mock(return_value="one cat")
        workflow = dict(system_override="", safety="SFW", nsfw_injection="", remove_bad=False, remove_terms="", shuffle=False, spaces=False, max_tags=0)
        self.api = ui_functions("_coerce_bool", "_transform_llm_settings",
            "_save_transform_llm_settings", "_save_processed_cache_inference_settings",
            "_run_llm_generation", "_inline_cache_transform", "_expand_or_polish", DB=self.db, normalize_sampling=normalize_sampling,
            TRANSFORM_LLM_SETTINGS_VERSION=1, TRANSFORM_LLM_SETTINGS_KEY="transform_llm_settings_v1",
            _run_llm_generation_impl=run_llm_generation,
            DEFAULT_LLM_SETTINGS={"provider": self.base["provider"]},
            PROVIDER_PROFILES={self.base["provider"]: {"default_endpoint": self.base["endpoint"]}},
            get_provider_profile=lambda provider: {"default_endpoint": self.base["endpoint"]},
            validate_endpoint=lambda value: value,
            _connection_settings=lambda *args: self.base,
            _safe_error=str, _workflow_settings=lambda: workflow,
            _load_system_prompt_profile=lambda *args: ("", ""),
            _canonical_action=lambda x: x, _canonical_preset=lambda x: x, _canonical_base_model=lambda x: x,
            _canonical_provider=lambda x: x, _canonical_output_mode=lambda x: x,
            _resolve_preset_model=lambda p, b: (p, b), _aligned_preset=lambda p, b: (p, False),
            build_operation_instruction=lambda *args: "Keep source", _static_prompt_reference=lambda x: [],
            build_system_prompt=lambda *args, **kwargs: "system", build_user_message=build_user_message,
            CREDENTIALS=SimpleNamespace(resolve=Mock(return_value="fake-test-key"), save=Mock(return_value=False), has_matching=Mock(return_value=False)), call_llm=self.llm,
            _MAX_RESPONSE_RETRIES=1,
                        _diversity_settings=lambda: {},
            _remember_diverse_output=lambda *args, **kwargs: True,
            _fallback_request_kwargs=lambda connection: {}, _finalize_generated_prompt=lambda r, *args, **kwargs: r)

    def test_defaults_use_processing_sampling_and_inherit_only_the_connection(self):
        settings = self.api._transform_llm_settings()
        self.assertEqual(settings["temperature"], 1.0)
        self.assertEqual(settings["top_p"], 0.9)
        self.assertFalse(settings["thinking_enabled"])
        self.assertTrue(settings["send_temperature"])
        for key in ("provider", "endpoint", "model"):
            self.assertEqual(settings[key], self.base[key])
        self.assertEqual(settings["fallback_model"], "")
        self.assertEqual(self.base["temperature"], 1.7)

    def test_obsolete_cache_profile_is_ignored(self):
        self.db.set_setting("processed_cache_inference_v1", {
            "temperature": 0.4, "top_p": 0.65, "top_k": 18,
            "timeout": 110, "max_tokens": 2200, "retry_count": 1,
        })
        settings = self.api._transform_llm_settings()
        self.assertEqual((settings["temperature"], settings["top_p"], settings["top_k"]), (1.0, 0.9, None))
        saved = self.db.get_setting("transform_llm_settings_v1")
        self.assertEqual(saved["provider"], self.base["provider"])
        self.assertEqual(saved["model"], self.base["model"])

    def test_save_and_reload_does_not_overwrite_main_settings(self):
        self.db.set_setting("llm_connections_v2", {"sentinel": "untouched"})
        message = self.api._save_processed_cache_inference_settings(0.15, 120, 2000, 0, "false", 0, "low", "true", 0.8, 25)
        self.assertIn("已保存", message)
        settings = self.api._transform_llm_settings()
        self.assertEqual((settings["temperature"], settings["top_p"], settings["top_k"]), (0.15, 0.8, 25))
        self.assertFalse(settings["thinking_enabled"])
        self.assertEqual(settings["retry_count"], 0)
        self.assertEqual(self.db.get_setting("llm_connections_v2"), {"sentinel": "untouched"})

    def test_transform_connection_is_independent_from_generation_connection(self):
        message = self.api._save_transform_llm_settings(
            "OpenAI Compatible", "http://transform.local/v1", "transform-model", "",
            0.35, 140, 2400, True, 1, False, 0, "medium", 0.7, 30,
        )
        self.assertIn("处理配置已保存", message)
        settings = self.api._transform_llm_settings()
        self.assertEqual(
            (settings["endpoint"], settings["model"], settings["temperature"]),
            ("http://transform.local/v1", "transform-model", 0.35),
        )
        self.assertEqual(self.base["endpoint"], "http://localhost/v1")
        self.api._inline_cache_transform("one cat", "Polish", "Danbooru Tags", "Auto", "", None)
        call = self.llm.call_args
        self.assertEqual(call.args[:4], ("OpenAI Compatible", "http://transform.local/v1", "transform-model", "fake-test-key"))
        self.assertEqual(call.args[6], 0.35)

    def test_cache_processing_uses_saved_parameters_in_actual_llm_call(self):
        self.api._save_processed_cache_inference_settings(0.2, 100, 1500, 0, False, 0, "low", True, 0.75, 20)
        result = self.api._inline_cache_transform("one cat", "Polish", "Danbooru Tags", "Auto", "", None)
        self.assertEqual(result[0], "one cat")
        call = self.llm.call_args
        self.assertEqual(call.args[6:10], (0.2, 100, 1500, True))
        self.assertEqual(call.kwargs["top_p"], 0.75)
        self.assertEqual(call.kwargs["top_k"], 20)
        self.assertEqual(call.kwargs["max_retries"], 0)
        self.assertEqual(call.args[:4], (self.base["provider"], self.base["endpoint"], self.base["model"], "fake-test-key"))

    def test_temperature_zero_and_retry_do_not_increase_conservative_sampling(self):
        self.api._save_processed_cache_inference_settings(0, 90, 2000, 0, False, 0, "", True, 0.9, None)
        self.llm.side_effect = ["", "one cat"]
        self.api._inline_cache_transform("one cat", "Polish", "Danbooru Tags", "Auto", "", None)
        self.assertEqual(len(self.llm.call_args_list), 2)
        self.assertEqual([call.args[6] for call in self.llm.call_args_list], [0.0, 0.0])


class CacheResourceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db = StudioDB(Path(self.tmp.name) / "cache-save.db")
        self.lock = threading.Lock()
        self.event = threading.Event()
        self.events = {"run": self.event}
        self.workflow = {"safety": "SFW"}
        self.connection = {"model": "first"}
        self.transform = Mock(return_value=("processed prompt", "ok"))
        self.save = Mock(return_value=10)
        self.load_workflow = Mock(side_effect=lambda: dict(self.workflow))
        self.load_connection = Mock(side_effect=lambda: dict(self.connection))
        self.load_profile = Mock(return_value=("supplement", "ok"))
        self.api = ui_functions(
            "_inline_cache_run", "_inline_cache_resume", "_inline_cache_process_stage",
            "_inline_cache_result_rows", "_inline_cache_stage_counts", "_inline_cache_stage_message",
            "_inline_cache_save", "_inline_cache_save_view", "_inline_cache_result_view",
            CACHE_PAGE_SIZE=50, DB=self.db,
            _INLINE_CACHE_PROCESS_LOCK=self.lock, _PNG_BATCH_CANCEL_LOCK=threading.Lock(),
            _PNG_BATCH_CANCEL_EVENTS=self.events, _png_batch_cancel_event=lambda key: (key, self.event),
            _workflow_settings=self.load_workflow, _transform_llm_settings=self.load_connection,
            _load_system_prompt_profile=self.load_profile, _inline_cache_transform=self.transform,
            _save_inline_processed_result=self.save, _safe_error=str,
            _canonical_action=lambda value: value, _canonical_preset=lambda value: value,
            _canonical_base_model=lambda value: value,
            _resolve_preset_model=lambda p, b: (p, "resolved-model"),
            _aligned_preset=lambda p, b: (p, False),
        )
        self.stage = {
            "tasks": [{"record": {"id": ident}, "source": f"source {ident}"} for ident in (1, 2)],
            "items": [], "errors": {}, "config": dict(action="Polish", preset="Tags", base_model="Auto",
                                                        resolved_model="resolved-model", instruction="keep scene"),
        }

    def save_stage(self):
        records = [self.db.get_prompt(self.db.save_prompt(f"raw {ident}")) for ident in (1, 2)]
        return {
            "tasks": [{"record": record, "source": f"source {record['id']}"} for record in records],
            "items": [{"record": record, "result": f"processed {record['id']}",
                       "preset": "Tags", "base_model": "resolved-model"} for record in records],
            "errors": {str(records[0]["id"]): "stale error"}, "complete": True,
            "config": dict(action="Polish", preset="Tags", base_model="Auto",
                            resolved_model="resolved-model", instruction="keep scene"),
        }

    def test_saving_current_removes_matching_task_and_error_and_resume_keeps_other_result(self):
        stage = self.save_stage()
        selected_id = stage["tasks"][0]["record"]["id"]
        remaining, message = self.api._inline_cache_save(stage, "当前结果", selected_id, "edited one")
        self.assertIn("已保存", message)
        self.assertEqual([task["record"]["id"] for task in remaining["tasks"]],
                         [stage["tasks"][1]["record"]["id"]])
        self.assertNotIn(str(selected_id), remaining["errors"])
        self.assertEqual([item["record"]["id"] for item in remaining["items"]],
                         [stage["items"][1]["record"]["id"]])
        resumed = list(self.api._inline_cache_resume(remaining, "run"))[-1][0]
        self.transform.assert_not_called()
        self.assertEqual(len(resumed["items"]), 1)
        self.assertTrue(resumed["complete"])

    def test_bulk_save_uses_selected_edited_result_for_matching_item(self):
        stage = self.save_stage()
        selected_id = stage["items"][0]["record"]["id"]
        self.api._inline_cache_save(stage, "全部处理结果", selected_id, "edited selected")
        self.assertEqual(self.db.get_prompt(selected_id)["prompt"], "edited selected")
        other_id = stage["items"][1]["record"]["id"]
        self.assertEqual(self.db.get_prompt(other_id)["prompt"], f"processed {other_id}")

    def test_bulk_save_rejects_blank_selected_edit_without_database_writes(self):
        stage = self.save_stage()
        selected_id = stage["items"][0]["record"]["id"]
        before = [self.db.get_prompt(item["record"]["id"]) for item in stage["items"]]
        remaining, message = self.api._inline_cache_save(stage, "全部处理结果", selected_id, "  ")
        self.assertIs(remaining, stage)
        self.assertIn("填写 Prompt", message)
        self.assertEqual([self.db.get_prompt(item["record"]["id"]) for item in stage["items"]], before)

    def test_processing_freezes_settings_once_and_resume_refreshes_once(self):
        stream = self.api._inline_cache_process_stage(self.stage, "run")
        next(stream)
        self.workflow["safety"] = "changed"
        self.connection["model"] = "changed"
        result = list(stream)[-1]
        self.assertTrue(result[0]["complete"])
        self.assertEqual(self.load_workflow.call_count, 1)
        self.assertEqual(self.load_connection.call_count, 1)
        self.load_profile.assert_called_once_with("Tags", "resolved-model")
        for call in self.transform.call_args_list:
            self.assertEqual(call.args[3], "resolved-model")
            self.assertEqual(call.kwargs["workflow_settings"]["safety"], "SFW")
            self.assertEqual(call.kwargs["connection_settings"]["model"], "first")
            self.assertEqual(call.kwargs["system_override"], "supplement")
        self.stage["items"].pop()
        list(self.api._inline_cache_resume(self.stage, "run"))
        self.assertEqual(self.load_connection.call_count, 2)
        self.assertEqual(self.transform.call_args.kwargs["connection_settings"]["model"], "changed")

    def test_busy_processor_is_nonblocking_and_does_not_call_llm(self):
        self.lock.acquire()
        try:
            result = list(self.api._inline_cache_process_stage(self.stage, "run"))
        finally:
            self.lock.release()
        self.assertEqual(len(result), 1)
        self.transform.assert_not_called()

    def test_cancel_during_progress_keeps_completed_results_and_releases_lock(self):
        stream = self.api._inline_cache_process_stage(self.stage, "run")
        next(stream)
        self.event.set()
        result = list(stream)[-1]
        self.assertFalse(result[0]["complete"])
        self.transform.assert_not_called()
        self.assertNotIn("run", self.events)
        self.assertFalse(self.lock.locked())

    def test_persistence_failure_pauses_and_resume_skips_successful_items(self):
        self.save.side_effect = [10, RuntimeError("disk full")]
        result = list(self.api._inline_cache_process_stage(self.stage, "run"))[-1]
        self.assertEqual(len(result[0]["items"]), 1)
        self.assertIn("disk full", result[0]["errors"]["2"])
        self.assertFalse(self.lock.locked())
        self.save.side_effect = None
        self.transform.reset_mock()
        resumed = list(self.api._inline_cache_resume(self.stage, "run"))[-1]
        self.assertTrue(resumed[0]["complete"])
        self.transform.assert_called_once()
        self.assertEqual(self.transform.call_args.args[0], "source 2")
        self.assertEqual(self.stage["errors"], {})

    def test_closing_progress_stream_releases_lock_and_cancel_handle(self):
        stream = self.api._inline_cache_process_stage(self.stage, "run")
        next(stream)
        self.assertTrue(self.lock.locked())
        stream.close()
        self.assertFalse(self.lock.locked())
        self.assertEqual(self.events, {})

    def test_filtered_transform_processes_every_record_without_a_limit(self):
        records = Mock(return_value=[{"id": ident, "prompt": "one cat"} for ident in range(501)])
        self.api._inline_cache_run.__globals__["_cache_records"] = records
        result = list(self.api._inline_cache_run("全部筛选结果", None, "", "", "全部", "全部",
            "Polish", "Tags", "Auto", "", "run"))[-1]
        self.assertIsNone(records.call_args.kwargs["limit"])
        self.assertEqual(self.transform.call_count, 501)
        self.assertEqual(len(result[0]["tasks"]), 501)
        self.assertEqual(len(result[0]["items"]), 501)
        self.assertTrue(result[0]["complete"])


class CachePagingTests(unittest.TestCase):
    def test_processed_results_page_reads_and_count_cover_the_full_filter(self):
        with tempfile.TemporaryDirectory() as folder:
            db = StudioDB(Path(folder) / "results.db")
            for ident in range(105):
                db.save_prompt(f"cat {ident}")
            db.save_prompt("dog")
            api = ui_functions(
                "_prompt_preview", "_processed_result_records", "_processed_result_choices",
                "_processed_result_rows", "_processed_result_view", "_processed_result_manage",
                "_selected_values", RESULT_DB=db, gr=GR, CACHE_PAGE_SIZE=50, _safe_error=str,
            )
            list_records = Mock(wraps=db.list_prompts)
            db.list_prompts = list_records

            result = api._processed_result_view("cat", 2)
            self.assertEqual(len(result), 5)
            self.assertEqual(len(result[0]["value"]), 50)
            self.assertEqual(result[0]["value"][0][0], 51)
            self.assertEqual(len(result[1]["choices"]), 50)
            self.assertEqual(result[1]["value"], [])
            self.assertIn("105", result[2])
            self.assertEqual(result[3:], (2, ""))
            self.assertEqual(list_records.call_args.kwargs["limit"], 50)
            self.assertEqual(list_records.call_args.kwargs["offset"], 50)

            last = api._processed_result_view("cat", 999)
            self.assertEqual(last[3], 3)
            self.assertEqual(len(last[0]["value"]), 5)
            selected = [str(row[1]) for row in last[0]["value"]]
            deleted = api._processed_result_manage("delete", "", "", "", selected, "cat", "selected", 3)
            self.assertEqual(deleted[3:], (2, ""))
            self.assertEqual(len(deleted[0]["value"]), 50)
            self.assertIn("100", deleted[2])
            self.assertEqual(db.count_prompts(), 101)

            empty = api._processed_result_view("absent", 999)
            self.assertEqual(empty[0]["value"], [])
            self.assertEqual(empty[1], {"choices": [], "value": []})
            self.assertEqual(empty[3:], (1, ""))

    def test_page_reads_only_visible_rows_but_count_matches_full_filter(self):
        with tempfile.TemporaryDirectory() as folder:
            db = StudioDB(Path(folder) / "cache.db")
            for ident in range(105):
                db.save_prompt(f"cat {ident}", output_mode="Tags", base_model="test")
            db.save_prompt("dog", output_mode="Tags", base_model="test")
            self.assertEqual(db.count_prompts("cat", "Tags", "test"), 105)
            api = ui_functions("_cache_records", "_cache_page_update", DB=db, gr=GR,
                CACHE_PAGE_SIZE=50, _canonical_preset=lambda value: value,
                _canonical_base_model=lambda value: value, _as_rows=lambda rows: rows,
                _cache_choices=lambda rows: [row["id"] for row in rows])
            list_records = Mock(wraps=db.list_prompts)
            db.list_prompts = list_records
            result = api._cache_page_update("cat", "Tags", "test", 2)
            self.assertEqual(len(result[0]["value"]), 50)
            self.assertEqual(result[0]["value"][0]["visible_position"], 51)
            self.assertIn("105", result[2])
            self.assertEqual(list_records.call_args.kwargs["limit"], 50)
            self.assertEqual(list_records.call_args.kwargs["offset"], 50)
            last = api._cache_page_update("cat", "Tags", "test", 999)
            self.assertEqual(last[-1], 3)
            self.assertEqual(len(last[0]["value"]), 5)


class UIEventContractTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tree = ast.parse((ROOT / "scripts/prompt_studio_ui.py").read_text(encoding="utf-8"))

    def event(self, owner, method="click"):
        return next(n for n in ast.walk(self.tree) if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
                    and isinstance(n.func.value, ast.Name) and n.func.value.id == owner and n.func.attr == method)

    def test_bulk_management_and_parameter_save_callback_arity(self):
        for owner, inputs, outputs in (("processed_result_manage_apply", 8, 5), ("cache_save", 10, 1)):
            with self.subTest(owner=owner):
                call = self.event(owner)
                args = {kw.arg: kw.value for kw in call.keywords}
                self.assertEqual(len(args["inputs"].elts), inputs)
                self.assertEqual(len(args["outputs"].elts) if isinstance(args["outputs"], ast.List) else 1, outputs)
                callback = next(n for n in self.tree.body if isinstance(n, ast.FunctionDef) and n.name == call.args[0].id)
                self.assertEqual(len(callback.args.args), inputs)

    def test_export_button_uses_json_default_without_input_components(self):
        event = self.event("export_button")
        callback = next(node for node in self.tree.body if isinstance(node, ast.FunctionDef)
                        and node.name == "_export_cache")
        self.assertEqual(event.args[0].id, "_export_cache")
        self.assertEqual(len(callback.args.defaults), 1)
        self.assertEqual(callback.args.defaults[0].value, "JSON")
        self.assertFalse(any(keyword.arg == "inputs" for keyword in event.keywords))

    def test_removed_hidden_cache_controls_have_no_stale_bindings(self):
        names = {node.id for node in ast.walk(self.tree) if isinstance(node, ast.Name)}
        element_ids = {node.value for node in ast.walk(self.tree) if isinstance(node, ast.Constant)
                       and isinstance(node.value, str)}
        self.assertNotIn("load_selected", names)
        self.assertNotIn("llm_prompt_studio_system_preview", element_ids)
        self.assertIn("selected_records", names)

    def test_cache_tables_show_only_prompt_fields(self):
        expected_headers = {
            "llm_prompt_studio_cache_table": ["序号", "ID", "格式", "模型", "提示词"],
            "llm_prompt_studio_processed_result_table": ["序号", "结果 ID", "格式", "模型", "处理结果"],
        }
        for elem_id, expected in expected_headers.items():
            table = next(node for node in ast.walk(self.tree)
                         if isinstance(node, ast.Call)
                         and isinstance(node.func, ast.Attribute)
                         and node.func.attr == "Dataframe"
                         and any(keyword.arg == "elem_id"
                                 and isinstance(keyword.value, ast.Constant)
                                 and keyword.value.value == elem_id
                                 for keyword in node.keywords))
            headers = next(keyword.value for keyword in table.keywords if keyword.arg == "headers")
            self.assertEqual([value.value for value in headers.elts], expected)

        api = ui_functions("_as_rows", "_processed_result_rows", "_prompt_preview",
                           CACHE_PAGE_SIZE=50)
        record = {
            "id": 7, "visible_position": 3, "output_mode": "Plain Prompt",
            "base_model": "SDXL", "prompt": "one character in a garden",
            "tags": "hidden tag",
        }
        expected_row = [3, 7, "Plain Prompt", "SDXL", "one character in a garden"]
        self.assertEqual(api._as_rows([record]), [expected_row])
        self.assertEqual(api._processed_result_rows([record]), [expected_row])
        names = {node.id for node in ast.walk(self.tree) if isinstance(node, ast.Name)}
        self.assertNotIn("record_negative_prompt", names)

    def test_cache_library_repeat_report_is_removed(self):
        function_names = {node.name for node in self.tree.body if isinstance(node, ast.FunctionDef)}
        element_ids = {node.value for node in ast.walk(self.tree)
                       if isinstance(node, ast.Constant) and isinstance(node.value, str)}
        names = {node.id for node in ast.walk(self.tree) if isinstance(node, ast.Name)}
        self.assertNotIn("_diversity_report_markdown", function_names)
        self.assertNotIn("diversity_report_button", names)
        self.assertNotIn("diversity_fixed_prompt", names)
        self.assertNotIn("llm_prompt_studio_diversity_report", element_ids)
        self.assertNotIn("llm_prompt_studio_diversity_fixed_prompt", element_ids)

    def test_delete_mode_hides_all_edit_controls(self):
        event = self.event("processed_result_manage_action", "change")
        callback = eval(compile(ast.Expression(event.args[0]), "ui-change", "eval"), {"gr": GR})  # noqa: S307 - evaluates the UI callback expression extracted from the repository source
        self.assertEqual(callback("delete"), [{"visible": False}] * 3)
        self.assertEqual(callback("edit"), [{"visible": True}] * 3)
        self.assertEqual(len(next(kw.value for kw in event.keywords if kw.arg == "outputs").elts), 3)

    def test_single_and_bulk_accordions_are_consolidated(self):
        titles = [n.args[0].value for n in ast.walk(self.tree) if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
                  and n.func.attr == "Accordion" and n.args and isinstance(n.args[0], ast.Constant)]
        self.assertIn("当前记录", titles)
        self.assertIn("批量管理", titles)
        self.assertNotIn("删除当前记录", titles)
        self.assertNotIn("按全库序号批量管理", titles)

    def test_png_import_defers_cache_query_to_single_chained_refresh(self):
        database = Mock()
        refresh = Mock(return_value=("table", "choices"))
        api = ui_functions(
            "_import_plugin_prompts", DB=database, gr=GR,
            _normalize_png_batch_payload=lambda payload: {
                "producer": {"name": "test"},
                "records": [{"prompt": {"positive": "one cat"}, "record_id": "1",
                             "image": {"filename": "one.png"}}],
            },
            _filtered_cache_updates=refresh, _safe_error=str,
        )
        database.save_prompts_batch.return_value = {"inserted": 1, "duplicates": 0}

        status, table, choices = api._import_plugin_prompts({"records": []})

        self.assertIn("导入完成", status)
        self.assertEqual(table, {})
        self.assertEqual(choices, {})
        refresh.assert_not_called()
        database.save_prompts_batch.assert_called_once()

    def test_png_import_event_has_one_cache_refresh_after_import(self):
        event = self.event("png_collector_pull")
        chained = next(node for node in ast.walk(self.tree) if isinstance(node, ast.Call)
                       and isinstance(node.func, ast.Attribute) and node.func.attr == "success"
                       and isinstance(node.func.value, ast.Call)
                       and isinstance(node.func.value.func, ast.Attribute)
                       and isinstance(node.func.value.func.value, ast.Name)
                       and node.func.value.func.value.id == "png_collector_pull")
        self.assertEqual(event.args[0].id, "_import_plugin_prompts")
        self.assertEqual(next(kw.value.id for kw in event.keywords if kw.arg == "inputs"), "png_batch_payload")
        self.assertEqual(chained.args[0].id, "_cache_page_update")
        self.assertEqual(len(next(kw.value for kw in event.keywords if kw.arg == "outputs").elts), 3)
        self.assertEqual(len(next(kw.value for kw in chained.keywords if kw.arg == "outputs").elts), 4)

    def test_original_cache_callbacks_keep_output_contracts(self):
        api = ui_functions("_load_selected_record", "_selected_values", "_apply_cache_edit",
                           DB=Mock(), gr=GR, _load_record=lambda ident: tuple(range(5)),
                           _cache_records=lambda *args: [{"id": 1, "prompt": "one cat"}],
                           _filtered_cache_updates=lambda *args: ({}, []))
        self.assertEqual(len(api._load_selected_record([])), 5)
        self.assertEqual(len(api._load_selected_record(["7"])), 5)
        self.assertEqual(len(api._apply_cache_edit("append", "", ", x", "", "全部", "全部")), 3)
        for owner, expected in (("delete_selected", 3), ("edit_apply", 3), ("delete_positions", 3)):
            event = self.event(owner)
            self.assertEqual(len(next(kw.value for kw in event.keywords if kw.arg == "outputs").elts), expected)


if __name__ == "__main__":
    unittest.main()
