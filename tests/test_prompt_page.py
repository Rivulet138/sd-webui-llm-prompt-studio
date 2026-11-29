"""Tests for the prompt page: diversity controls, prompt preview, library report."""
import collections
import random
import tempfile
import threading
import unittest
import uuid
from collections.abc import Iterable
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

from test_queue_regressions import StudioDB, ui_functions
import prompt_studio_core as core
from prompt_studio_core import _cosine, _tokens, build_operation_instruction, build_system_prompt
from prompt_studio_diversity import diversity_report, format_report

CONSTANTS = (
    "_DIVERSITY_SETTINGS_KEY",
    "_DIVERSITY_SETTINGS_DEFAULTS",
    "_DIVERSITY_CONTROL_KEYS",
    "_MAX_CONTENT_SIMILARITY",
    "_MAX_DIVERSITY_RETRIES",
    "_PROMPT_RULE_SETTINGS_KEY",
    "_PROMPT_RULE_DEFAULTS",
    "_PROMPT_RULE_CHOICES",
)

FUNCTIONS = (
    "_coerce_bool",
    "_diversity_int",
    "_diversity_float",
    "_save_diversity_settings",
    "_reset_diversity_settings",
    "_prompt_preview_text",
    "_diversity_report_markdown",
    "_prompt_rule_editor",
    "_save_prompt_rule",
    "_reset_prompt_rule",
    "_prompt_requirements_update",
)

WORKFLOW = {
    "preset": "Krea 2 Natural",
    "base_model": "Krea 2",
    "safety": "SFW",
    "nsfw_injection": "",
    "user_instruction": "",
    "system_override": "",
}


class PromptPageTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db = StudioDB(Path(self.tmp.name) / "prompt-page.db")
        self.addCleanup(core.set_prompt_rule_overrides, dict(core._PROMPT_RULE_OVERRIDES))
        core.set_prompt_rule_overrides({})
        self.save_workflow = Mock()
        self.api = ui_functions(
            *FUNCTIONS,
            constants=CONSTANTS,
            DB=self.db,
            PROMPT_RULE_DEFAULTS=core.PROMPT_RULE_DEFAULTS,
            set_prompt_rule_overrides=core.set_prompt_rule_overrides,
            _PROMPT_RULE_SETTINGS_LOCK=threading.Lock(),
            gr=SimpleNamespace(update=lambda **kwargs: kwargs, EventData=object),
            _save_workflow_values=self.save_workflow,
            _tokens=_tokens,
            _cosine=_cosine,
            Counter=collections.Counter,
            Iterable=Iterable,
            random=random,
            uuid=uuid,
            threading=threading,
            _safe_error=str,
            build_system_prompt=build_system_prompt,
            build_operation_instruction=build_operation_instruction,
            diversity_report=diversity_report,
            format_report=format_report,
            _workflow_settings=lambda: dict(WORKFLOW),
            _resolve_preset_model=lambda preset, model: (preset, model),
            _aligned_preset=lambda preset, model: (preset, False),
        )

    def test_rule_save_updates_the_editor_and_runtime_and_reset_removes_override(self):
        self.db.set_setting(self.api._PROMPT_RULE_SETTINGS_KEY, {"model.Anima Tags": "keep anima"})
        value, status = self.api._save_prompt_rule("全局规则", "  Custom policy {subject}  ")
        self.assertEqual(value, "Custom policy {subject}")
        self.assertIn("已保存", status)
        self.assertEqual(core.prompt_rule("policy"), value)
        self.assertEqual(self.db.get_setting(self.api._PROMPT_RULE_SETTINGS_KEY),
                         {"policy": value, "model.Anima Tags": "keep anima"})

        value, status = self.api._reset_prompt_rule("policy")
        self.assertEqual(value, core.PROMPT_RULE_DEFAULTS["policy"])
        self.assertIn("默认", status)
        self.assertEqual(core.prompt_rule("policy"), value)
        self.assertEqual(self.db.get_setting(self.api._PROMPT_RULE_SETTINGS_KEY),
                         {"model.Anima Tags": "keep anima"})
        self.assertEqual(core.prompt_rule("model.Anima Tags"), "keep anima")

    def test_default_rule_text_removes_only_its_override(self):
        self.api._save_prompt_rule("inline", "Custom inline contract")
        value, _ = self.api._save_prompt_rule("inline", self.api._PROMPT_RULE_DEFAULTS["inline"])
        self.assertEqual(value, self.api._PROMPT_RULE_DEFAULTS["inline"])
        self.assertNotIn("inline", self.db.get_setting(self.api._PROMPT_RULE_SETTINGS_KEY))

    def test_unknown_and_overlong_rules_leave_stored_and_runtime_rules_intact(self):
        self.api._save_prompt_rule("policy", "saved policy")
        for key, text in (("unknown", "replacement"), ("policy", "x" * 100001)):
            with self.subTest(key=key):
                value, status = self.api._save_prompt_rule(key, text)
                self.assertEqual(value, {})
                self.assertTrue(status)
                self.assertEqual(self.db.get_setting(self.api._PROMPT_RULE_SETTINGS_KEY),
                                 {"policy": "saved policy"})
                self.assertEqual(core.prompt_rule("policy"), "saved policy")

    def test_requirements_load_reads_saved_values_and_explicit_save_trims_inputs(self):
        self.api._prompt_requirements_update.__globals__["_workflow_settings"] = lambda: {
            **WORKFLOW, "nsfw_injection": "saved injection", "user_instruction": "saved instruction",
        }
        load = SimpleNamespace(target=None)
        self.assertEqual(self.api._prompt_requirements_update("incoming", "incoming", load),
                         ("saved injection", "saved instruction", ""))
        self.save_workflow.assert_not_called()

        save = SimpleNamespace(target=SimpleNamespace(elem_id="llm_prompt_studio_prompt_requirements_save"))
        self.assertEqual(self.api._prompt_requirements_update(" injection ", " instruction ", save),
                         ("injection", "instruction", "已保存。"))
        self.save_workflow.assert_called_once_with({"nsfw_injection": "injection", "user_instruction": "instruction"})

    def test_requirements_reject_overlong_instruction_and_report_storage_failure(self):
        save = SimpleNamespace(target=SimpleNamespace(elem_id="llm_prompt_studio_prompt_requirements_save"))
        injection, instruction, status = self.api._prompt_requirements_update("injection", "x" * 8001, save)
        self.assertEqual((injection, instruction), ({}, {}))
        self.assertIn("8000", status)
        self.save_workflow.assert_not_called()
        self.save_workflow.side_effect = ValueError("storage error")
        with self.assertLogs(level="ERROR"):
            injection, instruction, status = self.api._prompt_requirements_update("injection", "instruction", save)
        self.assertEqual((injection, instruction), ({}, {}))
        self.assertIn("storage error", status)

    # -- diversity controls -------------------------------------------------
    def test_save_clamps_out_of_range_values(self):
        message = self.api._save_diversity_settings(
            "yes", 99, "many", 5.0, "no", "true", 0)
        self.assertIn("已保存", message)
        stored = self.db.get_setting(self.api._DIVERSITY_SETTINGS_KEY, {})
        self.assertEqual(stored["recipe_dimensions"], 6)
        self.assertEqual(stored["retry_limit"], 1)
        self.assertLessEqual(stored["similarity_threshold"], 0.95)
        self.assertIs(stored["recipe_enabled"], True)
        self.assertIs(stored["memory_enabled"], False)
        self.assertIs(stored["batch_temperature_floor"], True)
        self.assertIs(stored["source_fold_duplicates"], False)

    def test_save_reports_the_effective_values(self):
        message = self.api._save_diversity_settings(True, 4, 2, 0.6, True, False, True)
        self.assertIn("维度 4", message)
        self.assertIn("重试 2", message)
        self.assertIn("阈值 0.60", message)
        self.assertIn("自动折叠重复输入", message)

    def test_reset_writes_defaults_in_control_order(self):
        result = self.api._reset_diversity_settings()
        self.assertEqual(len(result), len(self.api._DIVERSITY_CONTROL_KEYS) + 1)
        *values, message = result
        self.assertEqual(list(values), [self.api._DIVERSITY_SETTINGS_DEFAULTS[key]
                                        for key in self.api._DIVERSITY_CONTROL_KEYS])
        self.assertIn("默认", message)
        stored = self.db.get_setting(self.api._DIVERSITY_SETTINGS_KEY, {})
        self.assertEqual(stored["recipe_dimensions"], 3)

    # -- system prompt preview ---------------------------------------------
    def test_preview_returns_the_assembled_policy_prompt(self):
        text = self.api._prompt_preview_text()
        self.assertTrue(text.startswith("PROMPT POLICY V3"), text[:60])
        self.assertIn("<model_preset>", text)
        self.assertIn("<operation_template>", text)
        self.assertNotIn("预演失败", text)

    # -- library report -----------------------------------------------------
    def test_report_uses_the_shared_metrics_and_stays_read_only(self):
        for prompt in (
            "a young girl stands in a wooden kitchen holding a spoon",
            "a knight crouches on a stone bridge under heavy rain",
        ):
            self.db.save_prompt(prompt)
        before = (Path(self.tmp.name) / "prompt-page.db").read_bytes()
        markdown = self.api._diversity_report_markdown(100)
        self.assertIn("缓存库多样性", markdown)
        self.assertIn("Vendi", markdown)
        self.assertEqual((Path(self.tmp.name) / "prompt-page.db").read_bytes(), before)

    def test_report_handles_an_empty_library(self):
        self.assertIn("空", self.api._diversity_report_markdown(50))

    def test_report_limit_is_clamped(self):
        self.db.save_prompt("a lone lighthouse on a cliff at dusk")
        self.assertIn("缓存库多样性", self.api._diversity_report_markdown(999999))


if __name__ == "__main__":
    unittest.main()
