"""Focused regressions; all databases and Forge processing are isolated fakes."""
import ast
import hashlib
import json
import logging
from pathlib import Path
import re
import sqlite3
import sys
import tempfile
import threading
import time
import uuid
from types import ModuleType, SimpleNamespace
import unittest
from unittest.mock import Mock, patch
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from prompt_studio_core import MODEL_PRESET_FORMATS, StudioDB, prompt_rule, remove_prompt_overlap
from prompt_studio_core import normalize_sampling
from prompt_studio_native_cache import extract_claim, merge_prompt, validate_slot


def ui_functions(*names, constants=(), **context):
    """Extract top-level functions (and any named module constants) for focused tests.

    Runtime prompt templates are loaded with the real core rule resolver.
    ``constants`` lets a test pull another real module-level table (recipe
    dimensions, stop-token sets, settings defaults) instead of copying it, so the
    test cannot drift away from the implementation. Collected nodes are executed in
    source order, which keeps cross-constant references valid.
    """
    tree = ast.parse((ROOT / "scripts/prompt_studio_ui.py").read_text(encoding="utf-8"))
    wanted_constants = set(constants) | {
        "INLINE_DELTA_DIRECTIVE", "INLINE_FIXED_PROMPT_DIRECTIVE", "_COMPLETE_PROMPT_CONTRACT", "_RUNTIME_PROMPTS",
    }
    selected = []
    requested_names = set(names)
    if "_api_inline_generate" in requested_names or "_batch_generate" in requested_names:
        requested_names.update({"_template_preserves_fixed_prompt", "_compose_fixed_prompt",
                                "_uses_llm_fixed_prompt_decision", "_processed_kind_for_preset"})
    if "_inline_generate" in requested_names:
        requested_names.update({"_compose_fixed_prompt", "_uses_llm_fixed_prompt_decision",
                                "_processed_kind_for_preset"})
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name in requested_names:
            selected.append(node)
        elif wanted_constants and isinstance(node, (ast.Assign, ast.AnnAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            if any(getattr(target, "id", None) in wanted_constants for target in targets):
                selected.append(node)
    selected.sort(key=lambda node: (node.lineno, node.col_offset))
    namespace = dict(Any=Any, StudioDB=StudioDB, MODEL_PRESET_FORMATS=MODEL_PRESET_FORMATS, threading=threading, time=time, json=json, re=re,
                     hashlib=hashlib, uuid=uuid, prompt_rule=prompt_rule, remove_prompt_overlap=remove_prompt_overlap,
                     LOGGER=logging.getLogger("queue-test"), MAX_SERVER_QUEUE_REQUESTS=5000,
                     _canonical_preset=lambda value: str(value or "").strip())
    namespace.update(context)
    exec(compile(ast.Module(body=selected, type_ignores=[]), str(ROOT / "scripts/prompt_studio_ui.py"), "exec"), namespace)  # noqa: S102 - loads selected repository functions into an isolated test namespace
    return SimpleNamespace(**namespace)


class WD14LifecycleTests(unittest.TestCase):
    def test_batch_cleanup_releases_cached_model_without_masking_cleanup_errors(self):
        unload = Mock(return_value="反推模型已卸载。")
        api = ui_functions("_wd14_release_after_batch", unload_local_model=unload)
        self.assertEqual(api._wd14_release_after_batch(), "反推模型已卸载。")
        unload.assert_called_once_with()

        unload.reset_mock(side_effect=True)
        unload.side_effect = RuntimeError("already closed")
        self.assertEqual(api._wd14_release_after_batch(), "")
        unload.assert_called_once_with()


class QueueWorkerExitTests(unittest.TestCase):
    def test_pending_job_keeps_worker_alive_and_empty_queue_releases_reference(self):
        pending = True
        database = SimpleNamespace(has_pending_server_queue_jobs=lambda: pending)
        api = ui_functions(
            "_server_queue_worker_should_stop",
            DB=database,
            _SERVER_QUEUE_START_LOCK=threading.Lock(),
            _SERVER_QUEUE_THREAD=threading.current_thread(),
        )
        self.assertFalse(api._server_queue_worker_should_stop())
        self.assertIs(api._SERVER_QUEUE_THREAD, threading.current_thread())
        pending = False
        self.assertTrue(api._server_queue_worker_should_stop())
        self.assertIsNone(api._server_queue_worker_should_stop.__globals__["_SERVER_QUEUE_THREAD"])


    def test_enqueue_after_idle_check_starts_replacement_worker(self):
        checked = threading.Event()
        finish_check = threading.Event()
        pending_committed = threading.Event()
        started = threading.Event()
        pending = {"value": False}

        def has_pending_jobs():
            observed = pending["value"]
            checked.set()
            self.assertTrue(finish_check.wait(2))
            return observed

        class WorkerThread:
            def __init__(self, target, name, daemon):
                self.target = target
                self.name = name
                self.daemon = daemon

            def is_alive(self):
                return False

            def start(self):
                started.set()

        database = SimpleNamespace(
            has_pending_server_queue_jobs=has_pending_jobs,
            recover_server_queue=lambda **kwargs: 0,
        )
        api = ui_functions(
            "_server_queue_worker_should_stop", "_ensure_server_queue_worker",
            DB=database,
            threading=SimpleNamespace(current_thread=threading.current_thread, Thread=WorkerThread),
            _SERVER_QUEUE_START_LOCK=threading.Lock(),
            _SERVER_QUEUE_THREAD=None,
            _server_queue_worker=lambda: None,
            SERVER_QUEUE_PENDING_TTL=3600,
        )
        stop_result = []

        def stop_worker():
            api._SERVER_QUEUE_THREAD = threading.current_thread()
            stop_result.append(api._server_queue_worker_should_stop())

        stopping = threading.Thread(target=stop_worker)
        stopping.start()
        self.assertTrue(checked.wait(2))

        def enqueue_after_check():
            pending["value"] = True
            pending_committed.set()
            api._ensure_server_queue_worker()

        enqueueing = threading.Thread(target=enqueue_after_check)
        enqueueing.start()
        self.assertTrue(pending_committed.wait(2))
        finish_check.set()
        stopping.join(2)
        enqueueing.join(2)
        self.assertFalse(stopping.is_alive())
        self.assertFalse(enqueueing.is_alive())
        self.assertEqual(stop_result, [True])
        self.assertTrue(started.is_set())
        self.assertTrue(pending["value"])


class QueueDatabaseTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db = StudioDB(Path(self.tmp.name) / "queue.db")

    def enqueue(self, count=1):
        self.db.enqueue_server_queue("batch", [{"id": f"job-{i}", "request": f"prompt {i}"} for i in range(count)])

    def test_token_guards_completion(self):
        self.enqueue()
        job = self.db.claim_server_queue_job()
        self.assertTrue(job["claim_token"])
        self.assertFalse(self.db.update_server_queue_job(job["id"], "completed", expected_claim_token="wrong"))
        self.assertTrue(self.db.server_queue_job_is_active(job["id"], job["claim_token"]))
        self.assertTrue(self.db.update_server_queue_job(job["id"], "completed", prompt="done", expected_claim_token=job["claim_token"]))
        self.assertFalse(self.db.update_server_queue_job(job["id"], "error", expected_claim_token=job["claim_token"]))

    def test_cancel_pending_and_running_cannot_be_overwritten(self):
        self.enqueue(3)
        job = self.db.claim_server_queue_job()
        self.assertEqual(self.db.cancel_server_queue("batch"), 3)
        self.assertFalse(self.db.update_server_queue_job(job["id"], "completed", expected_claim_token=job["claim_token"]))
        self.assertFalse(self.db.server_queue_job_is_active(job["id"], job["claim_token"]))
        self.assertEqual({r["status"] for r in self.db.list_server_queue("batch")}, {"cancelled"})
        self.assertIsNone(self.db.claim_server_queue_job())

    def test_stale_running_is_unknown_not_requeued(self):
        self.enqueue()
        job = self.db.claim_server_queue_job()
        with self.db._connection() as conn:
            conn.execute("UPDATE server_queue_jobs SET updated_at=0")
        self.assertEqual(self.db.recover_server_queue(), 1)
        self.assertEqual(self.db.list_server_queue("batch")[0]["status"], "error")
        self.assertIsNone(self.db.claim_server_queue_job())
        self.assertFalse(self.db.update_server_queue_job(job["id"], "completed", expected_claim_token=job["claim_token"]))

    def test_live_claim_excluded_from_recovery(self):
        self.enqueue()
        job = self.db.claim_server_queue_job()
        with self.db._connection() as conn:
            conn.execute("UPDATE server_queue_jobs SET updated_at=0")
        self.assertEqual(self.db.recover_server_queue(active_claim_tokens=[job["claim_token"]]), 0)

    def test_5000_jobs_snapshot_is_complete(self):
        self.enqueue(5000)
        self.assertEqual(len(self.db.list_server_queue("batch")), 5000)
        api = ui_functions("_server_queue_snapshot", DB=self.db)
        snapshot = api._server_queue_snapshot("batch")
        self.assertEqual(snapshot["counts"], {"pending": 5000})
        self.assertEqual(len(snapshot["jobs"]), 50)
        self.assertEqual(snapshot["jobs"][-1]["position"], 50)
        self.assertTrue(snapshot["jobs_truncated"])
        self.assertIn("等待", snapshot["status"])

    def test_queue_capacity_counts_all_batches_and_rolls_back_overflow(self):
        with patch.object(StudioDB, "MAX_SERVER_QUEUE_JOBS", 3, create=True):
            self.enqueue(2)
            self.db.claim_server_queue_job()
            with self.assertRaisesRegex(ValueError, "3"):
                self.db.enqueue_server_queue("overflow", [
                    {"id": "extra-1", "request": "one"}, {"id": "extra-2", "request": "two"},
                ])
            self.assertEqual(self.db.list_server_queue("overflow"), [])
            self.assertEqual(self.db.count_server_queue("batch"), {"pending": 1, "running": 1})
            self.db.cancel_server_queue("batch")
            self.assertEqual(self.db.enqueue_server_queue("next", [{"request": "new"}]), 1)

    def test_duplicate_jobs_report_actual_insert_count_at_capacity(self):
        with patch.object(StudioDB, "MAX_SERVER_QUEUE_JOBS", 1, create=True):
            job = {"id": "same", "request": "one"}
            self.assertEqual(self.db.enqueue_server_queue("batch", [job, job]), 1)
            self.assertEqual(self.db.enqueue_server_queue("batch", [job]), 0)

    def test_expired_pending_jobs_free_capacity_before_enqueue(self):
        self.enqueue()
        with self.db._connection() as conn:
            conn.execute("UPDATE server_queue_jobs SET created_at=0")
        with patch.object(StudioDB, "MAX_SERVER_QUEUE_JOBS", 1, create=True):
            self.assertEqual(self.db.enqueue_server_queue("fresh", [{"request": "fresh"}]), 1)
        self.assertEqual(self.db.count_server_queue("batch"), {"expired": 1})

    def test_independent_database_instances_share_atomic_queue_capacity(self):
        other = StudioDB(self.db.path)
        barrier = threading.Barrier(2)
        results = []

        def submit(db, batch):
            barrier.wait(timeout=5)
            try:
                results.append(db.enqueue_server_queue(batch, [{"request": "a"}, {"request": "b"}]))
            except ValueError:
                results.append("full")

        with patch.object(StudioDB, "MAX_SERVER_QUEUE_JOBS", 3, create=True):
            threads = [threading.Thread(target=submit, args=(db, batch))
                       for db, batch in ((self.db, "one"), (other, "two"))]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(timeout=10)
                self.assertFalse(thread.is_alive())
        self.assertCountEqual(results, [2, "full"])
        self.assertEqual(sum(len(self.db.list_server_queue(batch)) for batch in ("one", "two")), 2)

    def test_active_cancel_event_not_released_early(self):
        self.enqueue()
        event = threading.Event()
        event.set()
        active = {"batch"}
        events = {"batch": event}
        api = ui_functions("_release_server_queue_cancel_event", DB=self.db,
                           _SERVER_QUEUE_CANCEL_LOCK=threading.Lock(),
                           _SERVER_QUEUE_CANCEL_EVENTS=events, _SERVER_QUEUE_ACTIVE_BATCHES=active)
        self.db.cancel_server_queue("batch")
        api._release_server_queue_cancel_event("batch")
        self.assertIs(events["batch"], event)
        active.clear()
        api._release_server_queue_cancel_event("batch")
        self.assertNotIn("batch", events)


class InputBoundaryTests(unittest.TestCase):
    def test_boolean_spellings(self):
        parse = ui_functions("_coerce_bool")._coerce_bool
        for value in (False, "false", "False", "0", "off", "no", "关闭", "", 0):
            with self.subTest(value=value):
                self.assertFalse(parse(value, True))
        for value in (True, "true", "1", "on", "yes", "开启", 1):
            with self.subTest(value=value):
                self.assertTrue(parse(value))
        self.assertTrue(parse(None, True))
        self.assertFalse(parse("unknown"))

    def test_direct_false_does_not_reject_nongeneration_queue(self):
        workflow = dict(preset="Danbooru Tags", base_model="Auto", safety="SFW", system_override="", nsfw_injection="", user_instruction="",
                        remove_bad=True, remove_terms="", shuffle=False, spaces=False, max_tags=0, structured_mode="Plain Prompt", region_count=1, save_score=0)
        connection = dict(temperature=1, timeout=90, max_tokens=8096, send_temperature=True, provider="OpenAI Compatible", endpoint="", model="")
        db = Mock()
        db.enqueue_server_queue.return_value = 1
        api = ui_functions("_coerce_bool", "_enqueue_server_queue", DB=db,
            _workflow_settings=lambda: workflow, _connection_settings=lambda: connection,
            _aligned_preset=lambda p, b: (p, False), uuid=SimpleNamespace(uuid4=lambda: SimpleNamespace(hex="batch")),
            _ensure_server_queue_worker=Mock(), _SERVER_QUEUE_WAKE=threading.Event(), _server_queue_snapshot=lambda b: {})
        result = api._enqueue_server_queue({"requests": ["prompt"], "target": "none", "config": {"direct_prompt": "false", "cache_result": "false"}})
        self.assertEqual(result["queued"], 1)
        config = db.enqueue_server_queue.call_args.args[1][0]["config"]
        self.assertIs(config["direct_prompt"], False)
        self.assertIs(config["cache_result"], False)

    def test_nested_queue_target_cannot_override_validated_target(self):
        workflow = dict(preset="Danbooru Tags", base_model="Auto", safety="SFW", system_override="", nsfw_injection="", user_instruction="",
                        remove_bad=True, remove_terms="", shuffle=False, spaces=False, max_tags=0, structured_mode="Plain Prompt", region_count=1, save_score=0)
        connection = dict(temperature=1, timeout=90, max_tokens=8096, send_temperature=True, provider="OpenAI Compatible", endpoint="", model="")
        db = Mock()
        db.enqueue_server_queue.return_value = 1
        api = ui_functions("_coerce_bool", "_enqueue_server_queue", DB=db,
            _workflow_settings=lambda: workflow, _connection_settings=lambda: connection,
            uuid=SimpleNamespace(uuid4=lambda: SimpleNamespace(hex="batch")),
            _ensure_server_queue_worker=Mock(), _SERVER_QUEUE_WAKE=threading.Event(), _server_queue_snapshot=lambda b: {})

        api._enqueue_server_queue({"requests": ["prompt"], "target": "none", "config": {"target": "txt2img"}})
        stored = db.enqueue_server_queue.call_args.args[1][0]
        self.assertEqual(stored["target"], "none")
        self.assertEqual(stored["config"]["target"], "none")

    def test_duplicate_inline_request_id_is_rejected_while_active(self):
        events = {}
        api = ui_functions("_inline_request_event",
            _INLINE_REQUEST_EVENTS=events, _INLINE_CANCELLED_REQUESTS={},
            _INLINE_REQUEST_CONTROL_LOCK=threading.Lock(),
            _prune_inline_cancelled_requests=lambda _now: None)
        first = api._inline_request_event("txt2img", "same-request")
        with self.assertRaisesRegex(ValueError, "already active"):
            api._inline_request_event("txt2img", "same-request")
        self.assertIs(events[("txt2img", "same-request")], first)

    def test_generated_prompt_survives_cache_write_failure(self):
        db = Mock()
        db.save_prompt.side_effect = sqlite3.OperationalError("database is locked")
        api = ui_functions(
            "_generate", DB=db,
            _canonical_provider=lambda value: value,
            _resolve_preset_model=lambda preset, model: (preset, model),
            _canonical_output_mode=lambda value: value,
            _BATCH_CONTEXT=SimpleNamespace(history=[]),
            build_operation_instruction=lambda *_args: "operation",
            build_system_prompt=lambda *_args, **_kwargs: "system",
            _connection_settings=lambda *_args: {},
            _diversity_settings=lambda: {"retry_limit": 0, "similarity_threshold": 0.82},
            _run_llm_generation=lambda *_args, **_kwargs: ("usable prompt", "system", 0),
            _remember_diverse_output=Mock(),
            _safe_error=str, LLMRequestError=RuntimeError,
        )
        result, _system, status = api._generate(
            request="a cat", source_tags="", preset="Danbooru Tags", system_override="",
            base_model="Auto", safety="SFW", nsfw_injection="", user_instruction="",
            provider="OpenAI Compatible", endpoint="", model="fake", api_key="",
            temperature=1.0, timeout=90, max_tokens=8096, send_temperature=True,
            remove_bad=True, remove_terms="", shuffle=False, spaces=False, max_tags=0,
            structured_mode="Plain Prompt", region_count=1, save_score=0, cache_result=True,
        )
        self.assertEqual(result, "usable prompt")
        self.assertIn("缓存未写入", status)

    def test_failed_enqueue_does_not_leak_cancel_event_or_start_worker(self):
        workflow = dict(preset="Danbooru Tags", base_model="Auto", safety="SFW", system_override="", nsfw_injection="", user_instruction="",
                        remove_bad=True, remove_terms="", shuffle=False, spaces=False, max_tags=0, structured_mode="Plain Prompt", region_count=1, save_score=0)
        connection = dict(temperature=1, timeout=90, max_tokens=0, send_temperature=True, provider="OpenAI Compatible", endpoint="", model="")
        db, worker = Mock(), Mock()
        db.enqueue_server_queue.side_effect = ValueError("queue full")
        events = {}
        api = ui_functions("_coerce_bool", "_enqueue_server_queue", DB=db,
            _workflow_settings=lambda: workflow, _connection_settings=lambda: connection,
            _aligned_preset=lambda p, b: (p, False), _ensure_server_queue_worker=worker,
            _SERVER_QUEUE_CANCEL_LOCK=threading.Lock(), _SERVER_QUEUE_CANCEL_EVENTS=events)
        with self.assertRaisesRegex(ValueError, "queue full"):
            api._enqueue_server_queue({"requests": ["prompt"]}, threading.Event())
        self.assertEqual(events, {})
        worker.assert_not_called()


class PngBatchConnectionTests(unittest.TestCase):
    def snapshot_api(self, transform_settings=None):
        return ui_functions(
            "_bounded_setting", "_coerce_bool",
            "_png_batch_connection_snapshot",
            constants=("DEFAULT_LLM_SETTINGS",),
            DEFAULT_LLM_SETTINGS={
                "provider": "OpenAI Compatible", "temperature": 1.0,
                "timeout": 90, "max_tokens": 8096,
            },
            _transform_llm_settings=lambda: dict(transform_settings or {}),
            _canonical_provider=lambda value: str(value or "").strip(),
            normalize_sampling=normalize_sampling,
        )

    def test_snapshot_overrides_visible_fields_and_preserves_hidden_transform_options(self):
        api = self.snapshot_api({
            "retry_count": 4, "top_p": 0.65, "top_k": 18,
            "thinking_enabled": True, "thinking_budget": 4096,
            "reasoning_effort": "high",
            "fallback_provider": "Other", "fallback_endpoint": "http://fallback",
            "fallback_model": "fallback-model",
        })
        source = {
            "retry_count": 4, "top_p": 0.65, "top_k": 18,
            "thinking_enabled": True, "thinking_budget": 4096,
            "reasoning_effort": "high",
            "fallback_provider": "Other", "fallback_endpoint": "http://fallback",
            "fallback_model": "fallback-model",
        }
        snapshot = api._png_batch_connection_snapshot(
            source, "OpenAI Compatible", "http://batch", "batch-model",
            0, 0, 0, False,
        )
        self.assertEqual(snapshot["provider"], "OpenAI Compatible")
        self.assertEqual(snapshot["endpoint"], "http://batch")
        self.assertEqual(snapshot["model"], "batch-model")
        self.assertEqual(snapshot["temperature"], 0.0)
        self.assertEqual(snapshot["timeout"], 5)
        self.assertEqual(snapshot["max_tokens"], 0)
        self.assertFalse(snapshot["send_temperature"])
        self.assertEqual(
            {key: snapshot[key] for key in (
                "retry_count", "top_p", "top_k", "thinking_enabled", "thinking_budget",
                "reasoning_effort", "fallback_provider", "fallback_endpoint", "fallback_model",
            )},
            {key: source[key] for key in (
                "retry_count", "top_p", "top_k", "thinking_enabled", "thinking_budget",
                "reasoning_effort", "fallback_provider", "fallback_endpoint", "fallback_model",
            )},
        )
        source["retry_count"] = 0
        source["top_p"] = 0.1
        self.assertEqual(snapshot["retry_count"], 4)
        self.assertEqual(snapshot["top_p"], 0.65)

    def test_snapshot_reads_saved_transform_profile_when_explicit_settings_are_absent(self):
        api = self.snapshot_api({"retry_count": 3, "top_p": 0.8, "top_k": 25})
        snapshot = api._png_batch_connection_snapshot(
            None, "OpenAI Compatible", "http://saved", "saved-model",
            0.2, 90, 0, True,
        )
        self.assertEqual(snapshot["retry_count"], 3)
        self.assertEqual(snapshot["top_p"], 0.8)
        self.assertEqual(snapshot["top_k"], 25)
        self.assertEqual(snapshot["max_tokens"], 0)

    def test_inline_json_batch_forwards_complete_transform_connection(self):
        calls = []

        def fake_png_batch(*args, **kwargs):
            calls.append((args, kwargs))
            yield ("payload", [], 1, "", "ok", None)

        workflow = {
            "preset": "Danbooru Tags", "base_model": "Auto / checkpoint default",
            "system_override": "", "safety": "SFW", "nsfw_injection": "",
            "user_instruction": "", "remove_bad": True, "remove_terms": "",
            "shuffle": False, "spaces": False, "max_tags": 0,
            "structured_mode": "Plain Prompt", "region_count": 1,
        }
        connection = {
            "provider": "OpenAI Compatible", "endpoint": "http://transform",
            "model": "transform-model", "temperature": 0.2, "timeout": 90,
            "max_tokens": 0, "send_temperature": True, "retry_count": 4,
            "top_p": 0.65, "top_k": 18, "thinking_enabled": True,
            "thinking_budget": 4096, "reasoning_effort": "high",
        }
        api = ui_functions(
            "_inline_json_batch_run", _workflow_settings=lambda: workflow,
            _transform_llm_settings=lambda: connection,
            _png_batch_run=fake_png_batch,
            _canonical_action=lambda value: value,
            _canonical_variation_mode=lambda value: value,
            _canonical_preset=lambda value: value,
            _canonical_base_model=lambda value: value,
            PRESETS={"Danbooru Tags"},
            MODEL_PRESET_GUIDANCE={"Auto / checkpoint default": ""},
            _aligned_preset=lambda preset, base_model: (preset, False),
        )
        list(api._inline_json_batch_run("{}", "Convert", "Danbooru Tags", "Auto / checkpoint default"))
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0][1]["connection_settings"], connection)
        self.assertEqual(calls[0][0][23], "independent")

    def test_png_batch_passes_frozen_snapshot_to_transform(self):
        calls = []

        def fake_transform(*args, **kwargs):
            calls.append((args, kwargs))
            return "processed", "ok"

        class FakeGr:
            @staticmethod
            def update(**kwargs):
                return kwargs

        payload = {"records": [{"record_id": "one", "image": {"filename": "one.png"},
                                "prompt": {"positive": "1girl, reading"}}]}
        connection = {
            "retry_count": 4, "top_p": 0.65, "top_k": 18,
            "thinking_enabled": True, "thinking_budget": 4096,
            "reasoning_effort": "high",
        }
        api = ui_functions(
            "_bounded_setting", "_coerce_bool", "_png_batch_connection_snapshot", "_png_batch_run",
            constants=("DEFAULT_LLM_SETTINGS", "_PNG_BATCH_CANCEL_EVENTS", "_PNG_BATCH_CANCEL_LOCK"),
            DEFAULT_LLM_SETTINGS={"provider": "OpenAI Compatible", "temperature": 1.0,
                                  "timeout": 90, "max_tokens": 8096},
            _canonical_provider=lambda value: str(value or "").strip(),
            _canonical_action=lambda value: value,
            _canonical_preset=lambda value: value,
            _canonical_base_model=lambda value: value,
            _canonical_variation_mode=lambda value: value,
            _normalize_png_batch_payload=lambda value: payload,
            _png_batch_cancel_event=lambda value: ("event", threading.Event()),
            _png_batch_json=lambda value: value,
            _png_batch_current=lambda value, selection: (selection, "current"),
            _png_batch_selection_choices=lambda value: ([], []),
            _png_batch_table=lambda value: [],
            _processed_kind_for_preset=lambda value: "text",
            _independent_batch_directive=lambda position: "",
            _expand_or_polish=fake_transform,
            _transform_llm_settings=lambda: {},
            normalize_sampling=normalize_sampling,
            PNG_BATCH_SCHEMA="prompt_batch.v1",
            gr=FakeGr,
        )
        updates = list(api._png_batch_run(
            payload, "Convert", "Danbooru Tags", "", "Auto / checkpoint default", "SFW", "", "",
            "OpenAI Compatible", "http://batch", "batch-model", "", 0, 90, 0, False,
            variation_mode="faithful", connection_settings=connection,
        ))
        self.assertTrue(updates)
        self.assertEqual(len(calls), 1)
        forwarded = calls[0][1]["connection_settings"]
        self.assertIsNot(forwarded, connection)
        self.assertEqual(forwarded["max_tokens"], 0)
        self.assertEqual(forwarded["retry_count"], 4)
        self.assertEqual(forwarded["top_p"], 0.65)
        self.assertEqual(forwarded["top_k"], 18)
        self.assertTrue(forwarded["thinking_enabled"])
        connection["retry_count"] = 0
        self.assertEqual(forwarded["retry_count"], 4)


class ServerQueueSettingsTests(unittest.TestCase):
    def test_malformed_numeric_config_is_bounded_without_losing_zero_tokens(self):
        generate = Mock(return_value=("generated", "system", "ok"))
        api = ui_functions(
            "_bounded_setting", "_coerce_bool", "_server_queue_prepare_prompt",
            _generate=generate,
            normalize_sampling=normalize_sampling,
            _independent_batch_directive=lambda position, lenses: "batch",
        )
        config = {
            "temperature": "not-a-number", "timeout": "invalid", "max_tokens": 0,
            "max_tags": "bad", "region_count": "bad", "save_score": "NaN",
            "retry_count": "bad", "thinking_budget": "bad",
            "top_p": "invalid", "top_k": "invalid",
        }
        job = {"request": "make an image", "batch_id": "batch", "position": 1}
        result = api._server_queue_prepare_prompt(job, config, [], set(), threading.Event())
        self.assertEqual(result, ("generated", "ok", False))
        call = generate.call_args
        self.assertEqual(call.args[12:15], (1.0, 90, 0))
        self.assertEqual(call.args[20:24], (0, "Plain Prompt", 1, 0.0))
        snapshot = call.kwargs["connection_settings"]
        self.assertEqual(snapshot["retry_count"], 2)
        self.assertIsNone(snapshot["top_p"])
        self.assertIsNone(snapshot["top_k"])
        self.assertEqual(snapshot["thinking_budget"], 0)



class NativeCacheContextTests(unittest.TestCase):
    class StableDiffusionProcessingTxt2Img:
        pass

    class StableDiffusionProcessingImg2Img:
        pass

    def setUp(self):
        records = [
            {"id": 1, "prompt": "cached one"},
            {"id": 2, "prompt": "cached two"},
        ]
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db = StudioDB(Path(self.tmp.name) / "native.db")
        for record in records:
            self.db.save_prompt(record["prompt"])
        self.api = ui_functions(
            "_coerce_bool", "_native_cache_database", "_native_cache_merge_prompt",
            "_native_cache_cleanup_locked", "_native_cache_extract_claim", "_native_cache_prepare",
            "apply_native_cache_context", "_native_cache_release", "_native_cache_get_context",
            "prepare_native_cache_processing", "_native_cache_fail",
            "_native_cache_state", "_native_cache_slot",
            "_immutable_technical_tokens", "_strip_immutable_technical_tokens",
            "_restore_immutable_technical_tokens",
            constants=(
                "_NATIVE_CACHE_CONTEXTS", "_NATIVE_CACHE_CONTEXT_LOCK", "_NATIVE_CACHE_CONTEXT_TTL",
                "_NATIVE_CACHE_MARKER_START", "_NATIVE_CACHE_MARKER_END",
                "_NATIVE_CACHE_MARKER_ZERO", "_NATIVE_CACHE_MARKER_ONE",
                "_LORA_TOKEN_RE", "_TECHNICAL_TOKEN_RES",
            ),
            DB=self.db, RESULT_DB=self.db,
            _native_cache_extract_claim_impl=extract_claim,
            _native_cache_merge_prompt_impl=merge_prompt,
            _native_cache_slot_impl=validate_slot,
        )

    def marker(self, token):
        bits = "".join(f"{int(char, 16):04b}" for char in token)
        return (
            self.api._NATIVE_CACHE_MARKER_START
            + "".join(
                self.api._NATIVE_CACHE_MARKER_ONE if bit == "1" else self.api._NATIVE_CACHE_MARKER_ZERO
                for bit in bits
            )
            + self.api._NATIVE_CACHE_MARKER_END
        )

    def prepare(self, **overrides):
        payload = {
            "slot": "txt2img", "source": "cache", "after_id": 0, "total_images": 1,
            "base_prompt": "base", "write_mode": "append_end", "marker": "{{LLM}}",
            **overrides,
        }
        return self.api._native_cache_prepare(payload)

    def native_script(self, shared):
        tree = ast.parse((ROOT / "scripts/prompt_studio_native.py").read_text(encoding="utf-8"))
        namespace = {**vars(self.api), "shared": shared,
                     "scripts": SimpleNamespace(Script=object, AlwaysVisible=object())}
        exec(  # noqa: S102 - loads the repository class definition into an isolated test namespace
            compile(ast.Module(body=[node for node in tree.body if isinstance(node, ast.ClassDef)],
                        type_ignores=[]), "prompt_studio_native.py", "exec"), namespace
        )
        return namespace["Script"]()

    def test_native_hook_rejects_cancelled_or_missing_claim_and_interrupts_forge(self):
        for cancelled in (False, True):
            with self.subTest(cancelled=cancelled):
                token = self.prepare()["token"] if cancelled else "f" * 32
                if cancelled:
                    self.api._native_cache_release(token, False)
                p = self.StableDiffusionProcessingTxt2Img()
                p.prompt = "base" + self.marker(token)
                shared = SimpleNamespace(state=SimpleNamespace(interrupt=Mock()))
                bridge = self.native_script(shared)
                with self.assertRaises(ValueError):
                    bridge.process(p)
                shared.state.interrupt.assert_called_once_with()
                self.assertEqual(p.prompt, "base")
                self.assertIsNone(self.db.get_native_cache_cursor("txt2img", "cache"))

    def test_before_hook_strips_claim_before_inherited_hires_setup(self):
        token = self.prepare()["token"]
        p = self.StableDiffusionProcessingTxt2Img()
        p.prompt, p.hr_prompt = "base" + self.marker(token), ""
        self.native_script(SimpleNamespace()).before_process(p)
        self.assertEqual(p.prompt, "base")
        self.assertTrue(p._llm_prompt_studio_inherit_hr)

    def test_style_failure_interrupts_without_changing_negative_fields(self):
        prepared = self.prepare()
        p = self.StableDiffusionProcessingTxt2Img()
        p.prompt, p.styles = "base" + self.marker(prepared["token"]), ["style"]
        p.negative_prompt = negative = ["native negative"]
        shared = SimpleNamespace(state=SimpleNamespace(interrupt=Mock()),
                                 prompt_styles=SimpleNamespace(apply_styles_to_prompt=Mock(side_effect=RuntimeError("bad style"))))
        modules = ModuleType("modules")
        modules.shared = shared
        bridge = self.native_script(shared)
        bridge.before_process(p)
        with patch.dict(sys.modules, {"modules": modules}):
            with self.assertRaisesRegex(RuntimeError, "bad style"):
                bridge.process(p)
        shared.state.interrupt.assert_called_once_with()
        self.assertIs(p.negative_prompt, negative)
        self.assertEqual(self.db.get_native_cache_job(prepared["token"])["state"], "failed")
        self.assertIsNone(self.db.get_native_cache_cursor("txt2img", "cache"))

    def test_styles_applied_once_and_completed_release_is_idempotent(self):
        prepared = self.prepare()
        p = self.StableDiffusionProcessingTxt2Img()
        p.prompt, p.styles = "base" + self.marker(prepared["token"]), ["style"]
        style = Mock(side_effect=lambda prompt, styles: "styled " + prompt)
        modules = ModuleType("modules")
        modules.shared = SimpleNamespace(prompt_styles=SimpleNamespace(apply_styles_to_prompt=style))
        with patch.dict(sys.modules, {"modules": modules}):
            self.assertEqual(self.api.apply_native_cache_context(p), prepared["token"])
            self.assertEqual(self.api.apply_native_cache_context(p), prepared["token"])
        style.assert_called_once_with("base, cached one", ["style"])
        self.assertEqual(p.all_prompts, ["styled base, cached one"])
        for commit in (True, False):
            result = self.api._native_cache_release(prepared["token"], commit)
            self.assertEqual(result, {
                "released": True, "committed": True, "next_cursor": 1,
                "completed_count": 1, "state": "completed",
            })
        self.assertEqual(self.db.get_native_cache_cursor("txt2img", "cache"), 1)

    def test_native_comments_filter_positive_prompts_and_keep_raw_infotext(self):
        for comments_after in (False, True):
            with self.subTest(comments_after=comments_after):
                prepared = self.prepare(base_prompt="base # comment")
                p = self.StableDiffusionProcessingTxt2Img()
                p.prompt = "base # comment" + self.marker(prepared["token"])
                p.negative_prompt = negative = "negative # native"
                p._all_negative_prompts_c = raw_negative = [negative]
                shared = SimpleNamespace(opts=SimpleNamespace(enable_prompt_comments=True, save_prompt_comments=True))
                modules = ModuleType("modules")
                modules.shared = shared
                comments = ModuleType("modules.processing_scripts.comments")
                comments.strip_comments = Mock(side_effect=lambda text: text.split("#", 1)[0].rstrip())
                bridge = self.native_script(shared)
                with patch.dict(sys.modules, {"modules": modules, "modules.processing_scripts.comments": comments}):
                    bridge.before_process(p)
                    bridge.process(p)
                if comments_after:
                    p._all_prompts_c = p.all_prompts.copy()
                bridge.before_process_batch(p, batch_number=0)
                self.assertEqual(p.all_prompts, ["base"])
                self.assertEqual(p.main_prompt, "base")
                self.assertEqual(p._all_prompts_c, ["base # comment, cached one"])
                self.assertIs(p.negative_prompt, negative)
                self.assertIs(p._all_negative_prompts_c, raw_negative)

    def test_native_bridge_commits_at_injection_without_image_callbacks(self):
        prepared = self.prepare(total_images=2)
        p = self.StableDiffusionProcessingTxt2Img()
        p.prompt = "base" + self.marker(prepared["token"])
        p.batch_size, p.n_iter = 1, 2
        bridge = self.native_script(SimpleNamespace())
        bridge.before_process(p)
        bridge.process(p)
        self.assertEqual(p.all_prompts, ["base, cached one", "base, cached two"])
        job = self.db.get_native_cache_job(prepared["token"])
        self.assertEqual(job["state"], "completed")
        self.assertEqual(job["completed_count"], 2)
        self.assertEqual(self.db.get_native_cache_cursor("txt2img", "cache"), 2)
        for callback in ("postprocess_image", "postprocess_batch", "postprocess"):
            self.assertNotIn(callback, vars(type(bridge)))

    def test_missing_marker_does_not_consume_pending_context(self):
        prepared = self.prepare()
        processing = self.StableDiffusionProcessingTxt2Img()
        processing.prompt = "base"

        self.assertIsNone(self.api.apply_native_cache_context(processing))
        self.assertEqual(self.api._NATIVE_CACHE_CONTEXTS[prepared["token"]]["state"], "pending")

    def test_marker_binds_exact_context_and_restores_prompt(self):
        prepared = self.prepare()
        processing = self.StableDiffusionProcessingTxt2Img()
        processing.prompt = "base" + self.marker(prepared["token"])

        self.assertEqual(self.api.apply_native_cache_context(processing), prepared["token"])
        self.assertEqual(processing.prompt, "base")
        self.assertEqual(processing.all_prompts, ["base, cached one"])
        self.assertEqual(processing.main_prompt, "base, cached one")
        self.assertEqual(self.api._NATIVE_CACHE_CONTEXTS[prepared["token"]]["state"], "completed")
        self.assertEqual(self.db.get_native_cache_job(prepared["token"])["completed_count"], 1)
        self.assertEqual(self.db.get_native_cache_cursor("txt2img", "cache"), 1)

    def test_reverse_token_order_consumes_the_matching_context(self):
        first = self.prepare(base_prompt="first")
        second = self.prepare(base_prompt="second")

        second_processing = self.StableDiffusionProcessingTxt2Img()
        second_processing.prompt = "second" + self.marker(second["token"])
        self.api.apply_native_cache_context(second_processing)
        self.assertEqual(second_processing.all_prompts, ["second, cached one"])

        first_processing = self.StableDiffusionProcessingTxt2Img()
        first_processing.prompt = "first" + self.marker(first["token"])
        self.api.apply_native_cache_context(first_processing)
        self.assertEqual(first_processing.all_prompts, ["first, cached one"])

    def test_slot_mismatch_does_not_consume_context(self):
        prepared = self.prepare(slot="txt2img")
        processing = self.StableDiffusionProcessingImg2Img()
        processing.prompt = "base" + self.marker(prepared["token"])

        self.assertIsNone(self.api.apply_native_cache_context(processing))
        self.assertEqual(self.api._NATIVE_CACHE_CONTEXTS[prepared["token"]]["state"], "pending")

    def test_release_before_injection_never_commits_and_cancel_is_idempotent(self):
        prepared = self.prepare(total_images=2)
        token = prepared["token"]
        self.assertEqual(self.api._native_cache_release(token, True), {
            "released": False, "committed": False, "next_cursor": 0,
            "completed_count": 0, "state": "pending",
        })
        released = self.api._native_cache_release(token, False)
        self.assertEqual(released, {
            "released": True, "committed": False, "next_cursor": 0,
            "completed_count": 0, "state": "cancelled",
        })
        for commit in (False, True):
            self.assertEqual(self.api._native_cache_release(token, commit), released)
        self.assertEqual(self.db.get_native_cache_job(token)["state"], "cancelled")
        self.assertIsNone(self.db.get_native_cache_cursor("txt2img", "cache"))


    def test_invalid_merge_is_rejected_before_job_creation(self):
        with self.assertRaisesRegex(ValueError, "标记"):
            self.prepare(write_mode="marker", base_prompt="no marker")
        with self.assertRaises(ValueError):
            self.prepare(write_mode="unknown")

    def test_only_positive_fields_change_and_explicit_hires_is_preserved(self):
        prepared = self.prepare(total_images=2)
        p = self.StableDiffusionProcessingTxt2Img()
        p.prompt = "base" + self.marker(prepared["token"])
        p.batch_size, p.n_iter = 1, 2
        original = {
            "negative_prompt": ["negative A", "negative B"],
            "all_negative_prompts": ["styled negative A", "styled negative B"],
            "main_negative_prompt": "main negative", "hr_prompt": "explicit hires",
            "all_hr_prompts": ["explicit hires A", "explicit hires B"],
            "hr_negative_prompt": "hires negative", "all_hr_negative_prompts": ["hires negatives"],
        }
        for key, value in original.items():
            setattr(p, key, value)
        self.api.prepare_native_cache_processing(p)
        self.api.apply_native_cache_context(p)
        for key, value in original.items():
            self.assertIs(getattr(p, key), value, key)
        self.assertEqual(p.all_prompts, ["base, cached one", "base, cached two"])

    def test_inherited_hires_uses_positive_per_image_prompts(self):
        prepared = self.prepare(total_images=2)
        p = self.StableDiffusionProcessingTxt2Img()
        p.prompt = "base" + self.marker(prepared["token"])
        p.hr_prompt, p.batch_size, p.n_iter = "", 2, 1
        self.api.prepare_native_cache_processing(p)
        p.hr_prompt = p.prompt
        self.api.apply_native_cache_context(p)
        self.assertEqual(p.all_hr_prompts, p.all_prompts)
        self.assertIsInstance(p.hr_prompt, str)

    def test_injection_persists_without_browser_and_release_is_idempotent(self):
        prepared = self.prepare(total_images=2)
        p = self.StableDiffusionProcessingTxt2Img()
        p.prompt = "base" + self.marker(prepared["token"])
        p.batch_size, p.n_iter = 1, 2
        self.api.apply_native_cache_context(p)
        self.api._NATIVE_CACHE_CONTEXTS.clear()
        fresh = StudioDB(self.db.path)
        job = fresh.get_native_cache_job(prepared["token"])
        self.assertEqual(job["state"], "completed")
        self.assertEqual(job["completed_count"], 2)
        self.assertTrue(job["committed"])
        self.assertEqual(job["next_cursor"], 2)
        self.assertEqual(fresh.get_native_cache_cursor("txt2img", "cache"), 2)
        with patch.dict(self.api._native_cache_release.__globals__, DB=fresh):
            first = self.api._native_cache_release(prepared["token"], True)
            self.assertEqual(first, {
                "released": True, "committed": True, "next_cursor": 2,
                "completed_count": 2, "state": "completed",
            })
            self.assertEqual(first, self.api._native_cache_release(prepared["token"], True))
            self.assertEqual(first, self.api._native_cache_release(prepared["token"], False))
        self.assertEqual(fresh.get_native_cache_job(prepared["token"]), job)
        self.assertEqual(fresh.get_native_cache_cursor("txt2img", "cache"), 2)

    def test_cancel_after_injection_keeps_entire_batch_committed(self):
        prepared = self.prepare(total_images=2)
        p = self.StableDiffusionProcessingTxt2Img()
        p.prompt = "base" + self.marker(prepared["token"])
        p.batch_size, p.n_iter = 1, 2
        self.api.apply_native_cache_context(p)
        result = self.api._native_cache_release(prepared["token"], False)
        self.assertEqual(result, {
            "released": True, "committed": True, "next_cursor": 2,
            "completed_count": 2, "state": "completed",
        })
        self.assertEqual(self.db.get_native_cache_job(prepared["token"])["state"], "completed")
        self.assertEqual(self.db.get_native_cache_cursor("txt2img", "cache"), 2)

    def test_exception_after_successful_injection_does_not_roll_back_batch(self):
        prepared = self.prepare(total_images=2)
        p = self.StableDiffusionProcessingTxt2Img()
        p.prompt = "base" + self.marker(prepared["token"])
        p.batch_size, p.n_iter = 1, 2
        shared = SimpleNamespace(state=SimpleNamespace(interrupt=Mock()))
        bridge = self.native_script(shared)
        bridge.before_process(p)

        def apply_then_raise(processing):
            self.api.apply_native_cache_context(processing)
            raise RuntimeError("failure after injection")

        with patch.dict(bridge.process.__globals__, apply_native_cache_context=apply_then_raise):
            with self.assertRaisesRegex(RuntimeError, "failure after injection"):
                bridge.process(p)
        shared.state.interrupt.assert_called_once_with()
        self.assertEqual(p.prompt, "base")
        self.assertEqual(p.all_prompts, ["base, cached one", "base, cached two"])
        job = self.db.get_native_cache_job(prepared["token"])
        self.assertEqual(job["state"], "completed")
        self.assertEqual(job["completed_count"], 2)
        self.assertEqual(self.db.get_native_cache_cursor("txt2img", "cache"), 2)
        self.assertTrue(self.api._native_cache_release(prepared["token"], False)["committed"])

    def test_server_cursor_is_used_when_client_does_not_override(self):
        prepared = self.prepare()
        p = self.StableDiffusionProcessingTxt2Img()
        p.prompt = "base" + self.marker(prepared["token"])
        self.api.apply_native_cache_context(p)
        self.assertEqual(self.db.get_native_cache_cursor("txt2img", "cache"), 1)
        next_job = self.prepare(after_id=None)
        self.assertEqual(next_job["after_id"], 1)
        self.assertNotIn("records", next_job)
        next_processing = self.StableDiffusionProcessingTxt2Img()
        next_processing.prompt = "base" + self.marker(next_job["token"])
        self.assertEqual(self.api.apply_native_cache_context(next_processing), next_job["token"])
        self.assertEqual(next_processing.all_prompts, ["base, cached two"])

    def test_prepare_returns_saved_state_and_resolves_cursor_without_client_read(self):
        for slot in ("txt2img", "img2img"):
            for source in ("cache", "processed_cache"):
                other_source = "processed_cache" if source == "cache" else "cache"
                config = {"source": source, "cache_enabled": True, "write_mode": "marker", "marker": "<saved>"}
                self.api._native_cache_state(slot, config)
                self.db.set_setting(f"native_cache_cursor:{slot}:{source}", 1)
                self.db.set_setting(f"native_cache_cursor:{slot}:{other_source}", 17)
                expected = {"config": config, "cursors": {source: 1, other_source: 17}}
                for override in ({}, {"after_id": None}, {"after_id": 0}):
                    with self.subTest(slot=slot, source=source, override=override):
                        payload = {"slot": slot, "source": source, "base_prompt": "base", **override}
                        state = Mock(wraps=self.api._native_cache_state)
                        with patch.dict(self.api._native_cache_prepare.__globals__, _native_cache_state=state):
                            prepared = self.api._native_cache_prepare(payload)
                        self.assertIn("cache_state", prepared)
                        self.assertEqual(prepared["cache_state"], expected)
                        state.assert_called_once_with(slot)
                        after_id = 0 if override.get("after_id") == 0 else 1
                        self.assertEqual(prepared["after_id"], after_id)
                        self.assertEqual(prepared["next_cursor"], after_id + 1)
                        self.assertEqual(prepared["count"], 1)
                        self.assertEqual(self.db.get_native_cache_job(prepared["token"])["after_id"], after_id)
                        self.assertNotIn("records", prepared)
                        self.assertEqual(self.db.get_native_cache_cursor(slot, source), 1)

    def test_terminal_contexts_release_text_without_changing_persisted_jobs(self):
        self.db.save_prompt("large cached prompt " * 2048)
        self.db.save_prompt("another large cached prompt " * 2048)
        for state in ("completed", "failed", "cancelled"):
            with self.subTest(state=state):
                prepared = self.prepare(after_id=2, total_images=2, base_prompt="base " * 4096,
                                        marker="unused marker " * 2048)
                token = prepared["token"]
                pending = self.db.get_native_cache_job(token)
                processing = self.StableDiffusionProcessingTxt2Img()
                processing.prompt = pending["base_prompt"] + self.marker(token)
                processing.batch_size, processing.n_iter = 1, 2
                if state == "completed":
                    self.api.apply_native_cache_context(processing)
                elif state == "failed":
                    self.api._native_cache_fail(processing)
                else:
                    self.api._native_cache_release(token, False)
                persisted = self.db.get_native_cache_job(token)
                self.assertEqual(persisted["state"], state)
                for key in ("records", "base_prompt", "marker"):
                    self.assertEqual(persisted[key], pending[key])
                first_release = None
                for commit in (None, False, True, False):
                    if commit is not None:
                        released = self.api._native_cache_release(token, commit)
                        if first_release is None:
                            first_release = released
                        self.assertEqual(released, first_release)
                    cached = self.api._NATIVE_CACHE_CONTEXTS[token]
                    self.assertEqual(cached["state"], state)
                    self.assertTrue({"records", "base_prompt", "marker"}.isdisjoint(cached))
                    self.assertLess(len(json.dumps(cached)), 512)
                    self.assertEqual(self.db.get_native_cache_job(token), persisted)
                self.assertEqual(first_release["committed"], state == "completed")
                self.assertEqual(first_release["completed_count"], 2 if state == "completed" else 0)

    def test_unfinished_contexts_reload_full_payload_from_database(self):
        for state in ("pending", "applying", "active"):
            with self.subTest(state=state):
                prepared = self.prepare(total_images=2)
                token = prepared["token"]
                if state in {"applying", "active"}:
                    self.assertTrue(self.db.transition_native_cache_job(token, "pending", "applying"))
                if state == "active":
                    self.assertTrue(self.db.transition_native_cache_job(token, "applying", "active"))
                persisted = self.db.get_native_cache_job(token)
                self.api._NATIVE_CACHE_CONTEXTS.clear()
                reopened = StudioDB(self.db.path)
                with patch.dict(self.api._native_cache_get_context.__globals__, DB=reopened):
                    self.assertEqual(self.api._native_cache_get_context(token), persisted)
                    released = self.api._native_cache_release(token, True)
                    self.assertFalse(released["released"])
                    self.assertFalse(released["committed"])
                    self.assertEqual(released["state"], state)
                    self.assertEqual(reopened.get_native_cache_job(token), persisted)
                    if state == "pending":
                        processing = self.StableDiffusionProcessingTxt2Img()
                        processing.prompt = "base" + self.marker(token)
                        processing.batch_size, processing.n_iter = 1, 2
                        self.assertEqual(self.api.apply_native_cache_context(processing), token)
                        self.assertEqual(processing.all_prompts, ["base, cached one", "base, cached two"])
                    else:
                        if state == "applying":
                            self.assertTrue(reopened.transition_native_cache_job(token, "applying", "active"))
                        self.assertEqual(reopened.complete_native_cache_job(token, 2)["state"], "completed")
                    self.assertTrue(self.api._native_cache_release(token, False)["committed"])
                    self.assertEqual(reopened.get_native_cache_cursor("txt2img", "cache"), 2)

    def test_configuration_survives_database_reopen(self):
        config = {"source": "processed_cache", "cache_enabled": True, "write_mode": "marker", "marker": "<cache>"}
        self.api._native_cache_state("img2img", config)
        reopened = StudioDB(Path(self.tmp.name) / "native.db")
        with patch.dict(self.api._native_cache_state.__globals__, DB=reopened):
            self.assertEqual(self.api._native_cache_state("img2img")["config"], config)
            self.assertEqual(self.api._native_cache_state("txt2img")["config"]["source"], "llm")
            self.assertFalse(self.api._native_cache_state("txt2img")["config"]["cache_enabled"])
        with self.assertRaises(ValueError):
            self.api._native_cache_state("other", config)

    def test_different_loader_tokens_in_one_batch_fail_before_cursor_commit(self):
        records = self.db.list_prompts(limit=None)
        self.db.edit_prompts([records[0]], "prompt", "set", "", "<lora:cat_style:0.6>")
        self.db.edit_prompts([records[1]], "prompt", "set", "", "<lora:dog_style:0.9>")
        prepared = self.prepare(total_images=2)
        processing = self.StableDiffusionProcessingTxt2Img()
        processing.prompt = "base" + self.marker(prepared["token"])
        processing.batch_size, processing.n_iter = 2, 1
        with self.assertRaisesRegex(ValueError, "不同 LoRA"):
            self.api.apply_native_cache_context(processing)
        self.assertEqual(self.db.get_native_cache_job(prepared["token"])["state"], "pending")
        self.assertIsNone(self.db.get_native_cache_cursor("txt2img", "cache"))

    def test_loader_profile_mismatch_is_rejected_for_both_slots_and_mixed_loader_shapes(self):
        records = self.db.list_prompts(limit=None)
        cases = (
            ("<lora:cat:0.7>", "<lora:dog:0.8>"),
            ("portrait", "portrait, <lora:cat:0.7>"),
            ("<lyco:cat:0.7>", "<hypernet:dog:0.8>"),
            ("<lora:cat:0.7>", "<lyco:dog:0.8>"),
        )
        for slot in ("txt2img", "img2img"):
            processing_type = (
                self.StableDiffusionProcessingTxt2Img if slot == "txt2img"
                else self.StableDiffusionProcessingImg2Img
            )
            for first_prompt, second_prompt in cases:
                with self.subTest(slot=slot, first=first_prompt, second=second_prompt):
                    records = self.db.list_prompts(limit=None)
                    self.db.edit_prompts([records[0]], "prompt", "set", "", first_prompt)
                    self.db.edit_prompts([records[1]], "prompt", "set", "", second_prompt)
                    prepared = self.prepare(slot=slot, total_images=2)
                    processing = processing_type()
                    processing.prompt = "base" + self.marker(prepared["token"])
                    processing.batch_size, processing.n_iter = 2, 1
                    with self.assertRaisesRegex(ValueError, "不同 LoRA"):
                        self.api.apply_native_cache_context(processing)
                    self.assertEqual(self.db.get_native_cache_job(prepared["token"])["state"], "pending")
                    self.assertIsNone(self.db.get_native_cache_cursor(slot, "cache"))

    def test_selectable_script_and_changed_batch_shape_are_rejected(self):
        with self.assertRaises(ValueError):
            self.prepare(selected_script="Prompts from file or textbox")
        prepared = self.prepare(total_images=2)
        p = self.StableDiffusionProcessingTxt2Img()
        p.prompt = "base" + self.marker(prepared["token"])
        p.batch_size, p.n_iter = 1, 1
        with self.assertRaises(ValueError):
            self.api.apply_native_cache_context(p)
        self.assertNotEqual(self.db.get_native_cache_job(prepared["token"])["state"], "active")

    def test_compatible_script_bridge_injects_once_with_actual_selection(self):
        title = "Krea2 + Anima 双阶段生成"
        prepared = self.prepare(selected_script=title, total_images=2)
        p = self.StableDiffusionProcessingTxt2Img()
        p.prompt = "base" + self.marker(prepared["token"])
        p.batch_size, p.n_iter = 2, 1
        p.script_args = (2,)
        p.scripts = SimpleNamespace(selectable_scripts=[
            SimpleNamespace(title=lambda: "Other"),
            SimpleNamespace(title=lambda: title, supports_native_cache_injection=True),
        ])
        shared = SimpleNamespace(state=SimpleNamespace(interrupt=Mock()))
        bridge = self.native_script(shared)
        modules = ModuleType("modules")
        modules.shared = shared
        with patch.dict(sys.modules, {"modules": modules}):
            for _ in range(2):
                self.assertEqual(bridge.apply_native_cache_for_script(p), prepared["token"])
        self.assertEqual(p.prompt, "base")
        self.assertEqual(p.all_prompts, ["base, cached one", "base, cached two"])
        self.assertEqual(self.db.get_native_cache_cursor("txt2img", "cache"), 2)
        shared.state.interrupt.assert_not_called()

    def test_script_title_capability_index_and_slot_are_checked_at_injection(self):
        title = "Krea2 + Anima 双阶段生成"
        for slot, selected_title, capability, index in (
            ("txt2img", title, False, 1),
            ("txt2img", "Other", True, 1),
            ("txt2img", title, True, 2),
            ("txt2img", title, True, "1"),
            ("img2img", title, True, 1),
        ):
            with self.subTest(slot=slot, title=selected_title, capability=capability, index=index):
                prepared = self.prepare(slot=slot)
                kind = self.StableDiffusionProcessingTxt2Img if slot == "txt2img" else self.StableDiffusionProcessingImg2Img
                p = kind()
                p.prompt = "base" + self.marker(prepared["token"])
                p.script_args = (index,)
                p.scripts = SimpleNamespace(selectable_scripts=[
                    SimpleNamespace(title=lambda: selected_title, supports_native_cache_injection=capability)])
                shared = SimpleNamespace(state=SimpleNamespace(interrupt=Mock()))
                with self.assertRaises(ValueError):
                    self.native_script(shared).apply_native_cache_for_script(p)
                shared.state.interrupt.assert_called_once_with()
                self.assertEqual(self.db.get_native_cache_job(prepared["token"])["state"], "failed")
                self.assertIsNone(self.db.get_native_cache_cursor(slot, "cache"))
        with self.assertRaises(ValueError):
            self.prepare(slot="img2img", selected_script=title)


class RenderCancellationTests(unittest.TestCase):
    def setUp(self):
        self.event = threading.Event()
        self.queue_lock = threading.Lock()
        self.state = SimpleNamespace(job="", interrupted=False)
        self.state.begin = lambda job: setattr(self.state, "job", job)
        self.state.end = lambda: setattr(self.state, "job", "")
        self.state.interrupt = Mock(side_effect=lambda: setattr(self.state, "interrupted", True))
        self.p = SimpleNamespace(close=Mock())
        self.progress = ModuleType("modules.progress")
        self.progress.pending_tasks = {}
        self.progress.current_task = None
        self.progress.add_task_to_queue = lambda task: self.progress.pending_tasks.update({task: True})
        def start(task):
            self.progress.current_task = task
            self.progress.pending_tasks.pop(task, None)
        self.progress.start_task = start
        self.progress.finish_task = lambda task: setattr(self.progress, "current_task", None)
        self.processing = SimpleNamespace(StableDiffusionProcessingTxt2Img=Mock(return_value=self.p), process_images=Mock(return_value=SimpleNamespace(images=[], js=lambda: "{}")))
        self.shared = SimpleNamespace(state=self.state, opts=SimpleNamespace(), total_tqdm=SimpleNamespace(clear=Mock()))
        modules = ModuleType("modules")
        modules.processing, modules.shared, modules.progress = self.processing, self.shared, self.progress
        call_queue = ModuleType("modules.call_queue")
        call_queue.queue_lock = self.queue_lock
        self.patcher = patch.dict(sys.modules, {"modules": modules, "modules.call_queue": call_queue, "modules.progress": self.progress})
        self.patcher.start()
        self.addCleanup(self.patcher.stop)
        self.api = ui_functions("_coerce_bool", "_parse_generation_settings", "_server_render_prompt")

    def test_render_saves_locally_without_inspecting_or_encoding_output(self):
        class Output:
            @property
            def images(self):
                raise AssertionError("Queue must not read images for return")

            def js(self):
                raise AssertionError("Queue must not serialize unused output")

        self.processing.process_images.return_value = Output()
        self.assertIsNone(self.api._server_render_prompt("cat", "txt2img", "job", cancel_event=self.event))
        self.processing.process_images.assert_called_once_with(self.p)
        self.assertFalse(self.processing.StableDiffusionProcessingTxt2Img.call_args.kwargs["do_not_save_samples"])
        self.p.close.assert_called_once()
        self.assertFalse(self.queue_lock.locked())

    def test_cancel_after_forge_rewrites_job_label(self):
        def process(p):
            self.state.job = "Batch 1 out of 2"
            self.event.set()
            deadline = time.monotonic() + 0.7
            while not self.state.interrupted and time.monotonic() < deadline:
                time.sleep(0.01)
            return SimpleNamespace(images=[], js=lambda: "{}")
        self.processing.process_images.side_effect = process
        self.api._server_render_prompt("cat", "txt2img", "job", cancel_event=self.event)
        self.state.interrupt.assert_called_once()
        self.assertFalse(self.queue_lock.locked())
        self.p.close.assert_called_once()

    def test_cancel_waiting_for_lock_never_interrupts_other_job(self):
        self.queue_lock.acquire()
        self.state.job = "another-task"
        self.event.set()
        try:
            with self.assertRaisesRegex(RuntimeError, "取消"):
                self.api._server_render_prompt("cat", "txt2img", "job", cancel_event=self.event)
            self.state.interrupt.assert_not_called()
            self.processing.process_images.assert_not_called()
            self.p.close.assert_called_once()
            self.assertNotIn("server-queue-job", self.progress.pending_tasks)
        finally:
            self.queue_lock.release()

    def test_finished_render_does_not_interrupt_later_task(self):
        self.api._server_render_prompt("cat", "txt2img", "job", {"generation_settings": {"enable_hr": "false"}}, self.event)
        self.assertIs(self.processing.StableDiffusionProcessingTxt2Img.call_args.kwargs["enable_hr"], False)
        self.state.job = "next-task"
        self.event.set()
        time.sleep(0.15)
        self.state.interrupt.assert_not_called()
        self.assertEqual(self.state.job, "next-task")


if __name__ == "__main__":
    unittest.main()
