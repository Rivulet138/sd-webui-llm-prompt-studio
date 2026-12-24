"""Standalone UI settings regressions with temporary stores and fake providers."""
import ast
import random
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from prompt_studio_core import (
    PROVIDER_PROFILES,
    CredentialStore,
    LLMRequestError,
    StudioDB,
    get_provider_profile,
    normalize_sampling,
    validate_endpoint,
)
from prompt_studio_generation import run_llm_generation
from test_queue_regressions import ui_functions


class LLMSettingsPersistenceTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.database_path = self.root / "settings.db"
        self.db = StudioDB(self.database_path)
        self.credentials = CredentialStore(self.root / "credentials.json")
        self.api = self.settings_api(self.db, self.credentials)

    def settings_api(self, database, credentials):
        return ui_functions(
            "_coerce_bool", "_canonical_provider", "_connection_store",
            "_connection_settings", "_transform_llm_settings", "_load_cache_inference_settings", "_credential_status",
            "_save_llm_settings", "_autosave_llm_settings",
            "_autosave_discovered_models", "_autosave_discovered_transform_models",
            "_discover_models", "_discover_fallback_model", "_discover_transform_models",
            "_save_transform_llm_settings",
            "_supports_top_k", "_fallback_status", "_load_provider_settings",
            "_load_transform_provider_settings", "_load_fallback_provider_settings",
            "_clear_llm_credentials", "_clear_llm_credential_input",
            constants=("DEFAULT_LLM_SETTINGS", "LLM_CONNECTION_SETTINGS_VERSION",
                       "TRANSFORM_LLM_SETTINGS_KEY", "TRANSFORM_LLM_SETTINGS_VERSION"),
            DB=database, CREDENTIALS=credentials, PROVIDER_PROFILES=PROVIDER_PROFILES,
            PROVIDER_VALUE_ALIASES={}, get_provider_profile=get_provider_profile,
            validate_endpoint=validate_endpoint, normalize_sampling=normalize_sampling,
            discover_provider_models=Mock(return_value=[]),
            _safe_error=str, gr=SimpleNamespace(update=lambda **values: values),
        )

    def test_fresh_generation_and_transform_profiles_are_blank_with_temperature_one(self):
        generation = self.api._connection_settings()
        processing = self.api._transform_llm_settings()

        self.assertEqual((generation["provider"], generation["endpoint"]), ("", ""))
        self.assertEqual(generation["temperature"], 1.0)
        self.assertEqual((processing["provider"], processing["endpoint"]), ("", ""))
        self.assertEqual(processing["temperature"], 1.0)
        self.assertEqual(self.api._credential_status("", ""), "请先选择服务商。")

    def test_cache_parameter_loader_returns_migrated_processing_temperature(self):
        self.db.set_setting("transform_llm_settings_v1", {
            "version": 1, "provider": "DeepSeek", "endpoint": "https://api.deepseek.com",
            "model": "deepseek-chat", "temperature": 0.35,
        })
        values = self.api._load_cache_inference_settings()
        self.assertEqual(values[0], 1.0)

    def test_save_and_apply_persists_provider_parameters_and_matching_api_key(self):
        result = self.api._save_llm_settings(
            "DeepSeek", "https://api.deepseek.com", "deepseek-chat", "secret-key",
            "", "", "", 1.0, 90, 4096, True, 2,
            False, 0, "", 0.85, None, "", "", "",
        )

        self.assertIn("生成配置已保存", result[0])
        reopened = StudioDB(self.database_path)
        stored = reopened.get_setting("llm_connections_v2")
        self.assertEqual(stored["active_provider"], "DeepSeek")
        self.assertEqual(stored["providers"]["DeepSeek"]["model"], "deepseek-chat")
        self.assertEqual(stored["providers"]["DeepSeek"]["temperature"], 1.0)
        self.assertEqual(stored["providers"]["DeepSeek"]["top_p"], 0.85)
        self.assertEqual(
            CredentialStore(self.credentials.path).resolve(
                "", "DeepSeek", "https://api.deepseek.com",
            ),
            "secret-key",
        )

    def test_legacy_temperatures_are_reset_once_and_new_values_can_be_saved(self):
        self.db.set_setting("llm_connections_v2", {
            "version": 7,
            "active_provider": "DeepSeek",
            "providers": {"DeepSeek": {
                "endpoint": "https://api.deepseek.com", "model": "deepseek-chat",
                "temperature": 0.35,
            }},
        })
        self.db.set_setting("transform_llm_settings_v1", {
            "version": 1, "provider": "DeepSeek", "endpoint": "https://api.deepseek.com",
            "model": "deepseek-chat", "temperature": 0.55,
        })

        self.assertEqual(self.api._connection_settings()["temperature"], 1.0)
        self.assertEqual(self.api._transform_llm_settings()["temperature"], 1.0)
        self.assertEqual(self.db.get_setting("llm_connections_v2")["version"], 8)
        self.assertEqual(self.db.get_setting("llm_connections_v2")["providers"]["DeepSeek"]["temperature"], 1.0)
        self.assertEqual(self.db.get_setting("transform_llm_settings_v1")["version"], 3)
        self.assertEqual(self.db.get_setting("transform_llm_settings_v1")["temperature"], 1.0)

        self.api._save_llm_settings(
            "DeepSeek", "https://api.deepseek.com", "deepseek-chat", "", "", "", "",
            0.35, 90, 8096, True, 2,
        )
        self.api._save_transform_llm_settings(
            "DeepSeek", "https://api.deepseek.com", "deepseek-chat", "",
            0.55, 90, 8096, True, 2,
        )
        restored = self.settings_api(StudioDB(self.database_path), CredentialStore(self.credentials.path))
        self.assertEqual(restored._connection_settings()["temperature"], 0.35)
        self.assertEqual(restored._transform_llm_settings()["temperature"], 0.55)

    def test_obsolete_single_connection_is_ignored(self):
        self.db.set_setting("llm_connection", {
            "provider": "DeepSeek", "endpoint": "https://old.example/v1",
            "model": "old-model", "temperature": 0.2,
        })
        settings = self.api._connection_settings()
        self.assertEqual((settings["provider"], settings["endpoint"], settings["model"]), ("", "", ""))
        self.assertEqual(settings["temperature"], 1.0)
        self.assertIsNone(self.db.get_setting("temperature_default_one_migrated"))

    def test_explicit_token_limit_is_preserved_without_version_migration(self):
        for limit in (0, 1024, 4096):
            with self.subTest(limit=limit):
                stored = {"version": self.api.LLM_CONNECTION_SETTINGS_VERSION, "active_provider": "DeepSeek",
                          "providers": {"DeepSeek": {"max_tokens": limit}}}
                self.db.set_setting("llm_connections_v2", stored)
                self.assertEqual(self.api._connection_settings()["max_tokens"], limit)
                self.assertEqual(self.db.get_setting("llm_connections_v2"), stored)

    def test_transform_save_persists_provider_parameters_and_matching_api_key(self):
        result = self.api._save_transform_llm_settings(
            "DeepSeek", "https://api.deepseek.com", "deepseek-chat", "processing-key",
            1.0, 90, 4096, True, 2, False, 0, "", 0.85, None,
        )

        self.assertIn("处理配置已保存", result)
        reopened = StudioDB(self.database_path)
        stored = reopened.get_setting("transform_llm_settings_v1")
        self.assertEqual(stored["provider"], "DeepSeek")
        self.assertEqual(stored["model"], "deepseek-chat")
        self.assertEqual(stored["temperature"], 1.0)
        self.assertEqual(stored["top_p"], 0.85)
        self.assertEqual(
            CredentialStore(self.credentials.path).resolve(
                "", "DeepSeek", "https://api.deepseek.com",
            ),
            "processing-key",
        )

    def test_custom_generation_and_fallback_settings_survive_restart(self):
        result = self.api._save_llm_settings(
            "OpenAI Compatible", "https://generation.example/v1", "custom-generator", "generation-key",
            "custom-backup", "/models/custom.gguf", "custom-version", 0.45, 125, 12000,
            False, 4, True, 2048, "high", 0.72, 37,
            "OpenRouter", "https://backup.example/v1", "backup-key",
        )
        self.assertIn("生成配置已保存", result[0])

        credentials = CredentialStore(self.credentials.path)
        restored = self.settings_api(StudioDB(self.database_path), credentials)._connection_settings()
        expected = {
            "provider": "OpenAI Compatible", "endpoint": "https://generation.example/v1",
            "model": "custom-generator", "fallback_provider": "OpenRouter",
            "fallback_endpoint": "https://backup.example/v1", "fallback_model": "custom-backup",
            "weights_path": "/models/custom.gguf", "model_version": "custom-version",
            "temperature": 0.45, "timeout": 125, "max_tokens": 12000,
            "send_temperature": False, "retry_count": 4, "thinking_enabled": True,
            "thinking_budget": 2048, "reasoning_effort": "high", "top_p": 0.72, "top_k": 37,
        }
        self.assertEqual(restored, expected)
        self.assertEqual(credentials.resolve("", restored["provider"], restored["endpoint"]),
                         "generation-key")
        self.assertEqual(credentials.resolve("", restored["fallback_provider"], restored["fallback_endpoint"]),
                         "backup-key")

    def test_custom_transform_settings_survive_restart_independently(self):
        self.api._save_llm_settings(
            "DeepSeek", "https://api.deepseek.com", "generation-model", "generation-key",
            "", "", "", 1.0, 90, 8096, True, 2,
        )
        generation_before = self.db.get_setting("llm_connections_v2")
        result = self.api._save_transform_llm_settings(
            "OpenAI Compatible", "https://processing.example/v1", "custom-processor", "processing-key",
            0.65, 175, 18000, False, 3, True, 4096, "medium", 0.81, 43,
        )
        self.assertIn("处理配置已保存", result)

        reopened = StudioDB(self.database_path)
        credentials = CredentialStore(self.credentials.path)
        restored = self.settings_api(reopened, credentials)._transform_llm_settings()
        self.assertEqual(restored, {
            "provider": "OpenAI Compatible", "endpoint": "https://processing.example/v1",
            "model": "custom-processor", "temperature": 0.65, "timeout": 175,
            "max_tokens": 18000, "send_temperature": False, "retry_count": 3,
            "thinking_enabled": True, "thinking_budget": 4096, "reasoning_effort": "medium",
            "top_p": 0.81, "top_k": 43,
            "fallback_provider": "", "fallback_endpoint": "", "fallback_model": "",
        })
        self.assertEqual(reopened.get_setting("llm_connections_v2"), generation_before)
        self.assertEqual(credentials.resolve("", restored["provider"], restored["endpoint"]),
                         "processing-key")

    def test_blank_keys_preserve_generation_fallback_and_processing_credentials(self):
        generation = [
            "OpenAI Compatible", "https://generation.example/v1", "custom-generator", "generation-key",
            "custom-backup", "", "", 0.45, 125, 12000, True, 4,
            False, 0, "", 0.72, 37, "OpenRouter", "https://backup.example/v1", "backup-key",
        ]
        processing = [
            "OpenAI Compatible", "https://processing.example/v1", "custom-processor", "processing-key",
            0.65, 175, 18000, True, 3, False, 0, "", 0.81, 43,
        ]
        self.api._save_llm_settings(*generation)
        self.api._save_transform_llm_settings(*processing)
        generation[3] = generation[-1] = processing[3] = ""
        generation[7] = 0.7
        processing[4] = 0.8
        result = self.api._save_llm_settings(*generation)
        transform_result = self.api._save_transform_llm_settings(*processing)
        self.assertIn("生成配置已保存", result[0])
        self.assertIn("处理配置已保存", transform_result)

        credentials = CredentialStore(self.credentials.path)
        self.assertEqual(credentials.resolve("", "OpenAI Compatible", generation[1]), "generation-key")
        self.assertEqual(credentials.resolve("", "OpenRouter", generation[-2]), "backup-key")
        self.assertEqual(credentials.resolve("", "OpenAI Compatible", processing[1]), "processing-key")
        restored = self.settings_api(StudioDB(self.database_path), credentials)
        self.assertEqual(restored._connection_settings()["temperature"], 0.7)
        self.assertEqual(restored._transform_llm_settings()["temperature"], 0.8)

    def test_generation_autosave_returns_status_and_persists_custom_endpoint(self):
        result = self.api._autosave_llm_settings(
            "OpenAI Compatible", "https://generation.example/v1", "custom-generator", "generation-key",
            "", "", "", 0.75, 100, 9000, True, 3,
        )
        self.assertIsInstance(result, str)
        self.assertIn("生成配置已保存", result)
        restored = self.settings_api(StudioDB(self.database_path), CredentialStore(self.credentials.path))
        self.assertEqual(restored._connection_settings()["endpoint"], "https://generation.example/v1")
        self.assertEqual(restored._connection_settings()["temperature"], 0.75)

    def test_provider_selection_clears_entered_keys_and_preserves_stored_credentials(self):
        self.credentials.save("OpenAI Compatible", "https://generation.example/v1", "generation-key")
        self.api._save_llm_settings(
            "OpenAI Compatible", "https://generation.example/v1", "custom-generator", "",
            "", "", "", 1.0, 90, 8096, True, 2,
        )
        self.api._save_transform_llm_settings(
            "OpenAI Compatible", "https://processing.example/v1", "custom-processor", "processing-key",
            1.0, 90, 8096, True, 2,
        )

        generation = self.api._load_provider_settings("OpenAI Compatible")
        processing = self.api._load_transform_provider_settings("OpenAI Compatible")
        fallback = self.api._load_fallback_provider_settings("OpenAI Compatible")
        disabled_fallback = self.api._load_fallback_provider_settings("")
        self.assertEqual(generation[0], "https://generation.example/v1")
        self.assertEqual(generation[-2:], ("", ""))
        self.assertEqual(processing[0], "https://processing.example/v1")
        self.assertEqual(processing[-1], "")
        self.assertEqual(fallback[-1], "")
        self.assertEqual(disabled_fallback[-1], "")
        self.assertTrue(self.credentials.has_matching("OpenAI Compatible", generation[0]))
        self.assertTrue(self.credentials.has_matching("OpenAI Compatible", processing[0]))

    def test_discovered_generation_model_is_saved_with_original_status(self):
        status = "已获取 3 个模型，也可手动填写 ID。"
        result = self.api._autosave_discovered_models(
            status, "OpenAI Compatible", "https://generation.example/v1", "discovered-generator",
            "generation-key", "discovered-backup", "", "", 0.75, 100, 9000, True, 3,
            False, 0, "", 0.85, 30, "OpenRouter", "https://backup.example/v1", "backup-key",
        )
        self.assertTrue(result.startswith(status))
        self.assertIn("生成配置已保存", result)
        credentials = CredentialStore(self.credentials.path)
        restored = self.settings_api(StudioDB(self.database_path), credentials)._connection_settings()
        self.assertEqual(restored["model"], "discovered-generator")
        self.assertEqual(restored["fallback_model"], "discovered-backup")
        self.assertEqual(credentials.resolve("", restored["provider"], restored["endpoint"]), "generation-key")
        self.assertEqual(credentials.resolve("", restored["fallback_provider"], restored["fallback_endpoint"]),
                         "backup-key")

    def test_discovered_processing_model_is_saved_with_original_status(self):
        status = "已获取 2 个处理模型，也可手动填写 ID。"
        result = self.api._autosave_discovered_transform_models(
            status, "OpenAI Compatible", "https://processing.example/v1", "discovered-processor",
            "processing-key", 0.65, 175, 18000, True, 3, False, 0, "", 0.81, 43,
        )
        self.assertTrue(result.startswith(status))
        self.assertIn("处理配置已保存", result)
        credentials = CredentialStore(self.credentials.path)
        restored = self.settings_api(StudioDB(self.database_path), credentials)._transform_llm_settings()
        self.assertEqual(restored["model"], "discovered-processor")
        self.assertEqual(restored["endpoint"], "https://processing.example/v1")
        self.assertEqual(credentials.resolve("", restored["provider"], restored["endpoint"]), "processing-key")

    def test_empty_model_discovery_preserves_current_models(self):
        self.api.discover_provider_models.return_value = []
        generation, status = self.api._discover_models(
            "OpenAI Compatible", "https://generation.example/v1", "", 30, "kept-generator",
        )
        fallback, fallback_status = self.api._discover_fallback_model(
            "OpenAI Compatible", "https://backup.example/v1", "", 30, "kept-backup",
        )
        processing, processing_status = self.api._discover_transform_models(
            "OpenAI Compatible", "https://processing.example/v1", "", 30, "kept-processor",
        )
        self.assertEqual(generation["value"], "kept-generator")
        self.assertEqual(generation["choices"], ["kept-generator"])
        self.assertIn("未获取到模型", status)
        self.assertEqual(fallback["value"], "kept-backup")
        self.assertIn("未获取到备用模型", fallback_status)
        self.assertEqual(processing["value"], "kept-processor")
        self.assertEqual(processing["choices"], ["kept-processor"])
        self.assertIn("未获取到处理模型", processing_status)

    def test_model_discovery_preserves_manual_current_value(self):
        self.api.discover_provider_models.return_value = ["fresh-model"]
        generation, _ = self.api._discover_models(
            "OpenAI Compatible", "https://generation.example/v1", "", 30, "manual-generator",
        )
        fallback, _ = self.api._discover_fallback_model(
            "OpenAI Compatible", "https://backup.example/v1", "", 30, "manual-backup",
        )
        processing, _ = self.api._discover_transform_models(
            "OpenAI Compatible", "https://processing.example/v1", "", 30, "manual-processor",
        )
        self.assertEqual(generation["value"], "manual-generator")
        self.assertEqual(generation["choices"], ["manual-generator", "fresh-model"])
        self.assertEqual(fallback["value"], "manual-backup")
        self.assertEqual(processing["value"], "manual-processor")
        self.assertEqual(processing["choices"], ["manual-processor", "fresh-model"])

    def test_failed_model_discovery_preserves_error_without_saving(self):
        generation_save = Mock()
        processing_save = Mock()
        api = ui_functions(
            "_autosave_discovered_models", "_autosave_discovered_transform_models",
            _autosave_llm_settings=generation_save,
            _save_transform_llm_settings=processing_save,
        )
        for status in ("获取模型失败，连接超时。可手动填写模型 ID。", "获取备用模型失败，认证失败。", ""):
            with self.subTest(status=status):
                self.assertEqual(api._autosave_discovered_models(status, "unused"), status)
                self.assertEqual(api._autosave_discovered_transform_models(status, "unused"), status)
        generation_save.assert_not_called()
        processing_save.assert_not_called()

    def test_clear_credentials_clears_input_so_later_autosave_keeps_key_deleted(self):
        values = [
            "OpenAI Compatible", "https://generation.example/v1", "custom-generator", "generation-key",
            "", "", "", 1.0, 90, 8096, True, 2,
        ]
        self.api._save_llm_settings(*values)
        message, cleared_input = self.api._clear_llm_credential_input(values[0], values[1])
        self.assertIn("已清除", message)
        self.assertEqual(cleared_input, "")
        values[3] = cleared_input
        self.api._autosave_llm_settings(*values)
        self.assertFalse(CredentialStore(self.credentials.path).has_matching(values[0], values[1]))


class LLMSettingsEventTests(unittest.TestCase):
    def setUp(self):
        tree = ast.parse((ROOT / "scripts/prompt_studio_ui.py").read_text(encoding="utf-8"))
        self.ui = next(node for node in tree.body if isinstance(node, ast.FunctionDef)
                       and node.name == "on_ui_tabs")

    def test_autosave_triggers_capture_all_editable_settings_without_loading_events(self):
        assignment_names = {
            "connection_inputs", "transform_connection_inputs",
            "connection_autosave_triggers", "transform_connection_autosave_triggers",
        }
        assignments = [node for node in ast.walk(self.ui) if isinstance(node, ast.Assign)
                       and any(isinstance(target, ast.Name) and target.id in assignment_names
                               for target in node.targets)]
        assignments.sort(key=lambda node: node.lineno)
        namespace = {
            node.id: SimpleNamespace(blur=f"{node.id}.blur", submit=f"{node.id}.submit",
                                     input=f"{node.id}.input", change=f"{node.id}.change")
            for assignment in assignments for node in ast.walk(assignment)
            if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load)
            and node.id not in {"control", "event"}
        }
        exec(compile(ast.Module(body=assignments, type_ignores=[]), "settings-events", "exec"), namespace)

        generation_text = {"endpoint", "api_key", "fallback_endpoint", "fallback_model", "fallback_api_key"}
        generation_controls = {"model", "temperature", "timeout", "max_tokens", "send_temperature",
                               "retry_count", "thinking_enabled", "thinking_budget", "reasoning_effort",
                               "top_p", "top_k"}
        processing_text = {"transform_endpoint", "transform_api_key"}
        processing_controls = {f"transform_{name}" for name in generation_controls}
        for name, text_controls, changed_controls in (
            ("connection_autosave_triggers", generation_text, generation_controls),
            ("transform_connection_autosave_triggers", processing_text, processing_controls),
        ):
            with self.subTest(triggers=name):
                expected = {f"{control}.{event}" for control in text_controls for event in ("blur", "submit")}
                expected.update(f"{control}.change" for control in changed_controls)
                self.assertEqual(set(namespace[name]), expected)

    def test_temperature_controls_default_to_one_and_cache_settings_refresh_on_tab_select(self):
        temperature_defaults = {}
        for assignment in ast.walk(self.ui):
            if not isinstance(assignment, ast.Assign):
                continue
            for target in assignment.targets:
                if isinstance(target, ast.Name) and target.id in {"temperature", "transform_temperature"}:
                    call = assignment.value
                    value = next(keyword.value for keyword in call.keywords if keyword.arg == "value")
                    temperature_defaults[target.id] = ast.literal_eval(value)
        self.assertEqual(temperature_defaults, {"temperature": 1.0, "transform_temperature": 1.0})
        source_tree = ast.parse((ROOT / "scripts/prompt_studio_ui.py").read_text(encoding="utf-8"))
        excluded_from_host_config = {
            target.value.id
            for assignment in ast.walk(source_tree)
            if isinstance(assignment, ast.Assign)
            and isinstance(assignment.value, ast.Constant)
            and assignment.value.value is True
            for target in assignment.targets
            if isinstance(target, ast.Attribute)
            and target.attr == "do_not_save_to_config"
            and isinstance(target.value, ast.Name)
            and target.value.id in {"temperature", "transform_temperature", "cache_temperature"}
        }
        self.assertEqual(excluded_from_host_config,
                         {"temperature", "transform_temperature", "cache_temperature"})

        helper = next(node for node in source_tree.body
                      if isinstance(node, ast.FunctionDef) and node.name == "_create_inline_cache_panel")
        cache_temperature = next(node for node in ast.walk(helper) if isinstance(node, ast.Assign)
                                 and any(isinstance(target, ast.Name) and target.id == "cache_temperature"
                                         for target in node.targets))
        cache_value = next(keyword.value for keyword in cache_temperature.value.keywords if keyword.arg == "value")
        self.assertEqual(ast.literal_eval(cache_value), 1.0)
        self.assertTrue(any(isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                            and node.func.attr == "select" for node in ast.walk(helper)))

    def test_transform_model_discovery_receives_the_unsaved_current_model(self):
        calls = [node for node in ast.walk(self.ui) if isinstance(node, ast.Call)
                 and isinstance(node.func, ast.Attribute) and isinstance(node.func.value, ast.Name)
                 and node.func.value.id == "transform_discover_models" and node.func.attr == "click"]
        self.assertEqual(len(calls), 1)
        inputs = next(keyword.value for keyword in calls[0].keywords if keyword.arg == "inputs")
        self.assertEqual([node.id for node in inputs.elts], [
            "transform_provider", "transform_endpoint", "transform_api_key", "transform_timeout", "transform_model",
        ])

    def test_autosave_updates_only_status_and_provider_selection_uses_user_input(self):
        calls = [node for node in ast.walk(self.ui) if isinstance(node, ast.Call)]
        expected = {
            "_autosave_llm_settings": ("connection_inputs", "test_status", "connection_autosave_triggers"),
            "_save_transform_llm_settings": (
                "transform_connection_inputs", "transform_status", "transform_connection_autosave_triggers",
            ),
        }
        found = set()
        for call in calls:
            if not (isinstance(call.func, ast.Attribute) and isinstance(call.func.value, ast.Name)
                    and call.func.value.id == "gr" and call.func.attr == "on"):
                continue
            kwargs = {keyword.arg: keyword.value for keyword in call.keywords}
            function = getattr(kwargs.get("fn"), "id", "")
            if function in expected:
                inputs, outputs, triggers = expected[function]
                self.assertEqual(kwargs["inputs"].id, inputs)
                self.assertEqual(kwargs["outputs"].id, outputs)
                self.assertEqual(kwargs["triggers"].id, triggers)
                found.add(function)
        self.assertEqual(found, set(expected))

        providers = {"provider", "transform_provider", "fallback_provider"}
        events = {(call.func.value.id, call.func.attr) for call in calls
                  if isinstance(call.func, ast.Attribute) and isinstance(call.func.value, ast.Name)
                  and call.func.value.id in providers}
        for provider in providers:
            self.assertIn((provider, "input"), events)
            self.assertNotIn((provider, "change"), events)

    def test_model_discovery_buttons_chain_conditional_autosave(self):
        expected = {
            "discover_models": ("_autosave_discovered_models", "test_status", "connection_inputs"),
            "fallback_discover_models": ("_autosave_discovered_models", "test_status", "connection_inputs"),
            "transform_discover_models": (
                "_autosave_discovered_transform_models", "transform_status", "transform_connection_inputs",
            ),
        }
        found = set()
        for call in ast.walk(self.ui):
            if not (isinstance(call, ast.Call) and isinstance(call.func, ast.Attribute)
                    and call.func.attr == "then" and isinstance(call.func.value, ast.Call)):
                continue
            trigger = call.func.value.func
            if not (isinstance(trigger, ast.Attribute) and trigger.attr == "click"
                    and isinstance(trigger.value, ast.Name) and trigger.value.id in expected):
                continue
            name = trigger.value.id
            function, status, inputs = expected[name]
            self.assertEqual(call.args[0].id, function)
            kwargs = {keyword.arg: keyword.value for keyword in call.keywords}
            self.assertEqual(kwargs["outputs"].id, status)
            self.assertEqual(kwargs["inputs"].elts[0].id, status)
            self.assertIsInstance(kwargs["inputs"].elts[1], ast.Starred)
            self.assertEqual(kwargs["inputs"].elts[1].value.id, inputs)
            found.add(name)
        self.assertEqual(found, set(expected))


class TemplateDimensionTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.database_path = Path(temporary.name) / "settings.db"
        self.db = StudioDB(self.database_path)
        self.api = ui_functions(
            "_coerce_bool", "_template_record", "_builtin_template_defaults",
            "_builtin_templates", "_custom_templates", "_save_custom_template",
            constants=("BUILTIN_TEMPLATE_CHOICES", "BUILTIN_TEMPLATES_SETTING",
                       "CUSTOM_TEMPLATES_SETTING"),
            DB=self.db, GENERAL_CREATIVE_REQUEST_TEMPLATE="General prompt",
            KEMONOMIMI_TEMPLATE="Character prompt", _INLINE_TEMPLATE_COMPONENTS={},
            _template_dropdown_update=lambda **values: values,
        )

    def save_and_reload(self, name, dimensions):
        message, *_ = self.api._save_custom_template(
            name, "Updated prompt", variation_dimensions=dimensions,
        )
        self.assertIn("已保存", message)
        reopened = StudioDB(self.database_path)
        builtin = name in {"general", "kemonimimi"}
        key = self.api.BUILTIN_TEMPLATES_SETTING if builtin else self.api.CUSTOM_TEMPLATES_SETTING
        self.assertEqual(reopened.get_setting(key)[name]["content"], "Updated prompt")
        return reopened.get_setting(key)[name]["variation_dimensions"]

    def test_builtin_and_custom_dimensions_accept_editor_text(self):
        for name in ("general", "kemonimimi", "My template"):
            with self.subTest(template=name):
                self.assertEqual(self.save_and_reload(name, " action, camera , , lighting "),
                                 ["action", "camera", "lighting"])
                records = (self.api._builtin_templates() if name != "My template"
                           else self.api._custom_templates())
                self.assertEqual(records[name]["variation_dimensions"],
                                 ["action", "camera", "lighting"])

    def test_dimensions_can_be_explicitly_cleared(self):
        for name in ("general", "kemonimimi", "My template"):
            for empty in ("", " , , ", []):
                with self.subTest(template=name, empty=empty):
                    self.save_and_reload(name, ["action"])
                    self.assertEqual(self.save_and_reload(name, empty), [])

    def test_list_dimensions_use_the_same_normalization(self):
        for name in ("general", "My template"):
            with self.subTest(template=name):
                self.assertEqual(self.save_and_reload(name, [" action ", "", " camera ", 7]),
                                 ["action", "camera", "7"])

    def test_record_normalizes_saved_text_and_retains_missing_field_fallback(self):
        fallback = {"variation_dimensions": ["lighting"]}
        self.assertEqual(self.api._template_record({}, fallback)["variation_dimensions"],
                         ["lighting"])
        for value, expected in ((" action, camera ", ["action", "camera"]),
                                ("", []), ([], []), (None, []), (17, [])):
            with self.subTest(value=value):
                self.assertEqual(self.api._template_record(
                    {"variation_dimensions": value}, fallback)["variation_dimensions"], expected)


class WildcardDirectoryTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.database_path = self.root / "settings.db"
        self.db = StudioDB(self.database_path)
        self.default = self.root / "default"
        self.custom = self.root / "custom"
        for directory, term in ((self.default, "default_term"), (self.custom, "custom_term")):
            directory.mkdir()
            (directory / "terms.txt").write_text(term + "\n", encoding="utf-8")
        self.workflow = dict(preset="Danbooru Tags", base_model="", system_profile_key="profile",
                             wildcard_path=str(self.default), user_instruction="Keep this instruction",
                             wd_model="custom-tagger")
        self.db.set_setting("workflow_settings_v1", self.workflow)

    def api(self, database):
        return ui_functions(
            "_index_wildcards", "_auto_index_wildcards", "_refresh_wildcard_view", "_save_workflow_values",
            constants=("_WILDCARD_INDEX_STATUS",),
            DB=database, DEFAULT_WILDCARDS=self.default,
            _workflow_settings=lambda: database.get_setting("workflow_settings_v1", {}),
            _resolve_preset_model=lambda preset, model: (preset, model),
            _system_prompt_profile_key=lambda *args: "profile",
            _stored_system_prompt_profile=lambda *args: "",
            gr=SimpleNamespace(update=lambda **values: values), _safe_error=str,
        )

    def test_successful_index_persists_directory_and_restart_keeps_custom_terms(self):
        status, matches, categories = self.api(self.db)._index_wildcards(str(self.custom))
        self.assertIn("索引完成", status)
        self.assertEqual(matches["choices"], ["custom_term"])
        self.assertIn("terms", categories["choices"])
        reopened = StudioDB(self.database_path)
        workflow = reopened.get_setting("workflow_settings_v1")
        self.assertEqual(workflow["wildcard_path"], str(self.custom))
        for key, value in self.workflow.items():
            if key != "wildcard_path":
                self.assertEqual(workflow[key], value)
        self.assertIn("共 1 个词条", self.api(reopened)._auto_index_wildcards())
        self.assertEqual(reopened.wildcard_matches(""), ["custom_term"])

    def test_failed_index_keeps_previous_directory_and_index(self):
        self.db.index_wildcards(self.default)
        status, *_ = self.api(self.db)._index_wildcards(str(self.root / "missing"))
        self.assertIn("索引失败", status)
        self.assertEqual(self.db.get_setting("workflow_settings_v1"), self.workflow)
        self.assertEqual(self.db.wildcard_matches(""), ["default_term"])

    def test_blank_selection_persists_effective_default_directory(self):
        self.db.set_setting("workflow_settings_v1", {**self.workflow, "wildcard_path": str(self.custom)})
        status, *_ = self.api(self.db)._index_wildcards("")
        self.assertIn("索引完成", status)
        self.assertEqual(self.db.get_setting("workflow_settings_v1")["wildcard_path"],
                         str(self.default))

    def initial_controls(self):
        tree = ast.parse((ROOT / "scripts/prompt_studio_ui.py").read_text(encoding="utf-8"))
        ui = next(node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == "on_ui_tabs")
        prefix = ui.body[:next(index for index, node in enumerate(ui.body) if isinstance(node, ast.With))]
        names = ("wildcard_status", "wildcard_category", "wildcard_results")
        controls = sorted((node for node in ast.walk(ui) if isinstance(node, ast.Assign)
                           and any(isinstance(target, ast.Name) and target.id in names for target in node.targets)),
                          key=lambda node: node.lineno)
        namespace = dict(self.api(self.db)._auto_index_wildcards.__globals__)
        namespace.update(
            _connection_settings=lambda: {}, _ranbooru_link_settings=lambda: {}, RESULT_DB=self.db,
            gr=SimpleNamespace(Markdown=lambda *args, **kwargs: args[0], Dropdown=lambda **kwargs: kwargs),
        )
        exec(compile(ast.Module(body=prefix + controls, type_ignores=[]), str(ROOT / "scripts/prompt_studio_ui.py"), "exec"), namespace)  # noqa: S102 - executes repository initialization and control expressions in isolation
        return tuple(namespace[name] for name in names)

    def test_first_ui_build_indexes_before_initializing_controls(self):
        with patch.object(self.db, "index_wildcards", wraps=self.db.index_wildcards) as index:
            status, category, results = self.initial_controls()
        index.assert_called_once_with(str(self.default))
        self.assertIn("共 1 个词条", status)
        self.assertEqual(category["choices"], ["全部", "terms"])
        self.assertEqual(results["choices"], ["default_term"])

    def test_first_ui_build_uses_saved_custom_directory(self):
        self.db.set_setting("workflow_settings_v1", {**self.workflow, "wildcard_path": str(self.custom)})
        status, category, results = self.initial_controls()
        self.assertIn("共 1 个词条", status)
        self.assertEqual(category["choices"], ["全部", "terms"])
        self.assertEqual(results["choices"], ["custom_term"])

    def test_startup_failure_is_visible_and_retains_cached_terms(self):
        self.db.index_wildcards(self.default)
        self.db.set_setting("workflow_settings_v1", {**self.workflow, "wildcard_path": str(self.root / "missing")})
        status, category, results = self.initial_controls()
        self.assertIn("索引失败", status)
        self.assertIn("missing", status)
        self.assertEqual(results["choices"], ["default_term"])
        self.assertEqual(category["choices"], ["全部", "terms"])

    def test_startup_without_saved_directory_uses_default(self):
        self.db.set_setting("workflow_settings_v1", {**self.workflow, "wildcard_path": ""})
        status = self.api(self.db)._auto_index_wildcards()
        self.assertIn("共 1 个词条", status)
        self.assertEqual(self.db.wildcard_matches(""), ["default_term"])

    def test_empty_lexicon_is_ready_with_zero_terms(self):
        (self.default / "terms.txt").unlink()
        status, category, results = self.initial_controls()
        self.assertIn("共 0 个词条", status)
        self.assertEqual(category["choices"], ["全部"])
        self.assertEqual(results["choices"], [])

    def test_restart_updates_added_and_deleted_lexicon_files(self):
        self.initial_controls()
        (self.default / "terms.txt").unlink()
        (self.default / "updated.txt").write_text("updated_term\n", encoding="utf-8")
        status, category, results = self.initial_controls()
        self.assertIn("共 1 个词条", status)
        self.assertEqual(category["choices"], ["全部", "updated"])
        self.assertEqual(results["choices"], ["updated_term"])

    def test_startup_failure_without_cache_keeps_controls_usable(self):
        self.db.set_setting("workflow_settings_v1", {**self.workflow, "wildcard_path": str(self.root / "missing")})
        status, category, results = self.initial_controls()
        self.assertIn("索引失败", status)
        self.assertEqual(category["choices"], ["全部"])
        self.assertEqual(results["choices"], [])
        status, matches, _ = self.api(self.db)._index_wildcards(str(self.custom))
        self.assertIn("索引完成", status)
        self.assertEqual(matches["choices"], ["custom_term"])

    def test_app_started_does_not_repeat_ui_index_and_supports_api_only(self):
        tree = ast.parse((ROOT / "scripts/prompt_studio_ui.py").read_text(encoding="utf-8"))
        callback = next(node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == "on_app_started")
        # Only run the index prelude, before unrelated FastAPI route registration.
        callback.body = callback.body[:next(index for index, node in enumerate(callback.body) if isinstance(node, ast.Try))]
        index = Mock()
        namespace = {"_auto_index_wildcards": index}
        exec(compile(ast.Module(body=[callback], type_ignores=[]), str(ROOT / "scripts/prompt_studio_ui.py"), "exec"), namespace)  # noqa: S102 - isolates the repository callback prelude
        namespace["on_app_started"](object(), object())
        index.assert_not_called()
        namespace["on_app_started"](None, object())
        index.assert_called_once_with()

    def test_browser_load_reads_latest_manual_index_without_scanning(self):
        api = self.api(self.db)
        api._auto_index_wildcards()
        (self.custom / "terms.txt").rename(self.custom / "new_category.txt")
        expected_status, *_ = api._index_wildcards(str(self.custom))
        with patch.object(self.db, "index_wildcards") as index:
            status, matches, categories = api._refresh_wildcard_view()
        index.assert_not_called()
        self.assertEqual(status, expected_status)
        self.assertEqual(matches["choices"], ["custom_term"])
        self.assertEqual(categories["choices"], ["全部", "new_category"])

    def test_browser_load_preserves_startup_error_and_manual_recovery(self):
        self.db.set_setting("workflow_settings_v1", {**self.workflow, "wildcard_path": str(self.root / "missing")})
        api = self.api(self.db)
        error = api._auto_index_wildcards()
        self.assertIn("索引失败", error)
        self.assertEqual(api._refresh_wildcard_view()[0], error)
        status, *_ = api._index_wildcards(str(self.custom))
        self.assertIn("索引完成", status)
        self.assertEqual(api._refresh_wildcard_view()[0], status)

    def test_browser_load_preserves_manual_index_failure(self):
        api = self.api(self.db)
        api._auto_index_wildcards()
        error, *_ = api._index_wildcards(str(self.root / "missing"))
        status, matches, _ = api._refresh_wildcard_view()
        self.assertEqual(status, error)
        self.assertIn("索引失败", status)
        self.assertEqual(matches["choices"], ["default_term"])


class BatchTemperatureFloorTests(unittest.TestCase):
    def setUp(self):
        self.connection = dict(retry_count=3, top_p=0.72, top_k=21, thinking_enabled=True,
                               thinking_budget=1024, reasoning_effort="high")
        self.settings = dict(batch_temperature_floor=True, recipe_enabled=False,
                             retry_limit=1, similarity_threshold=0.82)
        self.provider = Mock(return_value="1girl, reading")
        self.similarity = Mock(side_effect=[1.0, 0.0])
        self.runner = Mock(side_effect=run_llm_generation)
        self.api = ui_functions(
            "_coerce_bool", "_generate", "_batch_generate", "_run_llm_generation",
            constants=("_MIN_INDEPENDENT_BATCH_TEMPERATURE", "_MAX_CONTENT_SIMILARITY",
                       "_MAX_RESPONSE_RETRIES"),
            _canonical_provider=lambda value: value,
            _resolve_preset_model=lambda preset, model: (preset, model),
            _canonical_output_mode=lambda value: value,
            _connection_settings=lambda *args: dict(self.connection),
            _diversity_settings=lambda: dict(self.settings),
            _recent_diverse_outputs=lambda source: [],
            _diversity_exclusion_terms_from_outputs=lambda *args: [],
            _remember_diverse_output=Mock(),
            build_operation_instruction=lambda *args: "Generate",
            build_system_prompt=lambda *args, **kwargs: "system",
            _finalize_generated_prompt=lambda raw, *args: raw,
            LLMRequestError=LLMRequestError, _safe_error=str,
            _BATCH_CONTEXT=threading.local(), _BATCH_LOCK=threading.Lock(),
            _BATCH_CONTROL_LOCK=threading.Lock(), _BATCH_CANCEL=threading.Event(),
            _BATCH_ACTIVE_TASK_ID="", random=random,
            _normalize_generation_count=int,
            _build_inspiration_sources=lambda *args: (["a girl reading"], {}),
            _parse_batch_sources=lambda text: ([text], {}),
            _independent_batch_directive=lambda *args, **kwargs: "Vary allowed details.",
            _filtered_cache_updates=lambda *args: ({}, {}),
            _batch_output=lambda *args, **kwargs: (args, kwargs),
            gr=SimpleNamespace(update=lambda **values: values),
            DB=SimpleNamespace(save_prompts_batch=Mock(return_value=dict(
                inserted=1, duplicates=0, updated=0))),
            _run_llm_generation_impl=self.runner,
            CREDENTIALS=SimpleNamespace(resolve=lambda *args: "resolved-key"),
            call_llm=self.provider, build_user_message=lambda *args: "user message",
            _fallback_request_kwargs=lambda connection: {},
            _worst_content_similarity=self.similarity,
        )
        self.arguments = dict(
            preset="Danbooru Tags", system_override="", base_model="", safety="SFW",
            nsfw_injection="", user_instruction="", provider="OpenAI Compatible",
            endpoint="http://localhost/v1", model="fake", api_key="", temperature=0.0,
            timeout=73, max_tokens=1234, send_temperature=True,
            remove_bad=False, remove_terms="", shuffle=False, spaces=False, max_tags=0,
            structured_mode="Plain Prompt", region_count=1,
        )

    def generate(self, **changes):
        arguments = dict(self.arguments, request="a girl reading", source_tags="",
                         save_score=0, cache_result=False, batch_directive="Vary allowed details.",
                         preserve_inference_settings=True)
        arguments.update(changes)
        result, _, status = self.api._generate(**arguments)
        self.assertEqual(result, "1girl, reading", status)

    def assert_inference_settings(self, temperature, preserved=True):
        self.assertTrue(self.provider.called)
        for call in self.provider.call_args_list:
            self.assertEqual(call.args[6:10], (temperature, 73, 1234, self.arguments["send_temperature"]))
            for key, value in self.connection.items():
                provider_key = "max_retries" if key == "retry_count" else key
                self.assertEqual(call.kwargs[provider_key], value)
        for call in self.runner.call_args_list:
            self.assertEqual(call.args[14], preserved)
        self.assertEqual(self.connection, dict(retry_count=3, top_p=0.72, top_k=21,
                                             thinking_enabled=True, thinking_budget=1024,
                                             reasoning_effort="high"))

    def test_explicit_floor_applies_with_preserved_inference_settings(self):
        self.generate()
        self.assert_inference_settings(self.api._MIN_INDEPENDENT_BATCH_TEMPERATURE)

    def test_floor_stays_constant_across_diversity_retries(self):
        self.generate(batch_history=["1girl, reading"])
        self.assertEqual(self.provider.call_count, 2)
        self.assert_inference_settings(self.api._MIN_INDEPENDENT_BATCH_TEMPERATURE)

    def test_batch_entry_point_honors_opt_in_and_preserves_other_settings(self):
        output = list(self.api._batch_generate(
            source_text="a girl reading", skip_existing=False, skip_failed=False,
            generation_count=1, **self.arguments,
        ))
        self.assertTrue(output)
        self.assertEqual(output[-1][1]["result_rows"][0][2], "1girl, reading")
        self.assert_inference_settings(self.api._MIN_INDEPENDENT_BATCH_TEMPERATURE)
        self.api.DB.save_prompts_batch.assert_called_once()
        self.assertFalse(self.api._BATCH_LOCK.locked())

    def test_disabled_floor_keeps_zero_temperature(self):
        self.settings["batch_temperature_floor"] = False
        self.generate(batch_history=["1girl, reading"])
        self.assertEqual(self.provider.call_count, 2)
        self.assert_inference_settings(0.0)

    def test_ordinary_generation_keeps_zero_temperature(self):
        self.generate(batch_directive="")
        self.assert_inference_settings(0.0)

    def test_inline_delta_keeps_zero_temperature(self):
        self.generate(inline_delta=True)
        self.assert_inference_settings(0.0)

    def test_floor_does_not_reduce_higher_temperature(self):
        self.generate(temperature=1.4)
        self.assert_inference_settings(1.4)

    def test_floor_preserves_send_temperature_switch(self):
        self.arguments["send_temperature"] = False
        self.generate()
        self.assert_inference_settings(self.api._MIN_INDEPENDENT_BATCH_TEMPERATURE)

    def test_floor_still_applies_when_inference_preservation_is_disabled(self):
        self.generate(preserve_inference_settings=False)
        self.assert_inference_settings(self.api._MIN_INDEPENDENT_BATCH_TEMPERATURE, preserved=False)


if __name__ == "__main__":
    unittest.main()
