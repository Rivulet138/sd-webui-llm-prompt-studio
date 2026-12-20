"""Optional templates stay opt-in across generation controls and inline requests."""
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import test_frontend_backend_regressions as frontend_tests
import test_generation_processing as generation_tests
from test_queue_regressions import ui_functions


class OptionalTemplateTests(unittest.TestCase):
    def setUp(self):
        self.settings = {}
        self.api = ui_functions(
            "_coerce_bool", "_template_choices", "_template_request",
            "_request_with_template", "_default_template_choice", "_set_default_template",
            "_delete_custom_template", "_template_dropdown_update",
            constants=("BUILTIN_TEMPLATE_CHOICES", "DEFAULT_TEMPLATE_SETTING",
                       "CUSTOM_TEMPLATES_SETTING"),
            DB=SimpleNamespace(
                get_setting=lambda key, default=None: self.settings.get(key, default),
                set_setting=lambda key, value: self.settings.__setitem__(key, value),
            ),
            _builtin_templates=lambda: {"general": {"content": "Describe one scene."}},
            _custom_templates=lambda: self.settings.get("prompt_templates_v1", {}),
            _INLINE_TEMPLATE_COMPONENTS={}, gr=SimpleNamespace(update=lambda **values: values),
        )

    def test_new_install_and_explicit_blank_default_use_no_template(self):
        self.assertEqual(self.api._default_template_choice(), "")
        self.assertIn(("留空（不使用模板）", ""), self.api._template_choices())
        self.api._set_default_template("")
        self.assertEqual(self.api._default_template_choice(), "")

    def test_existing_saved_default_remains_selectable(self):
        self.api._set_default_template("general")
        self.assertEqual(self.api._default_template_choice(), "general")
        self.assertEqual(self.api._request_with_template("one cat", "general", False), "one cat")

    def test_empty_and_unknown_choices_never_fall_back_to_general(self):
        for choice in (None, "", "missing", "custom:missing"):
            with self.subTest(choice=choice):
                self.assertEqual(self.api._template_request(choice), "")
                self.assertEqual(self.api._request_with_template("one cat", choice, True), "one cat")

    def test_enabled_template_is_appended_once(self):
        request = self.api._request_with_template("one cat", "general", True)
        self.assertTrue(request.startswith("one cat\n\nOPTIONAL TEMPLATE DIRECTION"))
        self.assertIn("Describe one scene.", request)
        self.assertEqual(self.api._request_with_template(request, "general", True), request)

    def test_disabled_template_preserves_user_request(self):
        for enabled in (False, None, "false"):
            self.assertEqual(self.api._request_with_template("one cat", "general", enabled), "one cat")

    def test_deleting_default_template_resets_to_blank(self):
        self.settings["prompt_templates_v1"] = {"mine": {"content": "one scene"}}
        self.api._set_default_template("custom:mine")
        self.api._delete_custom_template("custom:mine")
        self.assertEqual(self.api._default_template_choice(), "")

    def test_inline_api_ignores_selection_until_explicitly_enabled(self):
        api, generate, *_ = frontend_tests.LiveModelSelectionTests().api()
        api._api_inline_generate.__globals__["_request_with_template"] = self.api._request_with_template
        api._api_inline_generate.__globals__["_template_preserves_fixed_prompt"] = lambda *_args: True
        for enabled in (None, False, True):
            with self.subTest(enabled=enabled):
                payload = {"slot": "txt2img", "request": "one cat", "template": "general"}
                if enabled is not None:
                    payload["template_enabled"] = enabled
                api._api_inline_generate(payload)
                request = generate.call_args.args[0]
                self.assertEqual("Describe one scene." in request, enabled is True)
                self.assertTrue(request.startswith("one cat"))

    def test_inline_api_rejects_non_boolean_enable_flag(self):
        api, generate, *_ = frontend_tests.LiveModelSelectionTests().api()
        with self.assertRaisesRegex(ValueError, "template_enabled must be a boolean"):
            api._api_inline_generate({"slot": "txt2img", "template_enabled": "false"})
        generate.assert_not_called()

    def test_frontend_preserves_explicit_blank_and_transmits_enable_flag(self):
        root = Path(__file__).resolve().parents[1]
        source = (root / "javascript/llm_prompt_studio_auto_loop.js").read_text(encoding="utf-8")
        self.assertIn('overrides.template ?? componentValue(inlineId(slot, "template_choice"), "")', source)
        self.assertIn('template_enabled: sharedConfig.templateEnabled === true', source)
        ui = (root / "scripts/prompt_studio_ui.py").read_text(encoding="utf-8")
        self.assertIn('label="启用模板", value=False', ui)
        self.assertNotIn('value=_template_request(_default_template_choice())', ui)


class BatchOptionalTemplateTests(unittest.TestCase):
    def setUp(self):
        self.batch = generation_tests.GenerationProcessingTests()
        self.batch.setUp()
        self.addCleanup(self.batch.doCleanups)
        self.template = "Describe one scene."

    def test_template_is_applied_to_every_list_source(self):
        self.batch.api._batch_generate.__globals__["_build_inspiration_sources"] = lambda *args: (
            ["first scene", "second scene"], {})
        self.batch.run_batch(template_instruction=self.template)
        self.assertEqual(
            [call.args[0] for call in self.batch.generate.call_args_list],
            [f"first scene\n\n{self.template}", f"second scene\n\n{self.template}"],
        )

    def test_override_sources_receive_template_once(self):
        complete = f"second scene\n\n{self.template}"
        self.batch.run_batch(sources_override=["first scene", complete], template_instruction=self.template)
        self.assertEqual(
            [call.args[0] for call in self.batch.generate.call_args_list],
            [f"first scene\n\n{self.template}", complete],
        )

    def test_empty_template_preserves_batch_sources(self):
        self.batch.run_batch(sources_override=["first scene", "second scene"], template_instruction="")
        self.assertEqual(
            [call.args[0] for call in self.batch.generate.call_args_list],
            ["first scene", "second scene"],
        )

    def test_continuous_random_source_rebuild_retains_template(self):
        builder = Mock(side_effect=lambda *args: ([f"scene {builder.call_count}"], {}))
        self.batch.api._batch_generate.__globals__["_build_inspiration_sources"] = builder
        generator = self.batch.api._batch_generate(**{
            **self.batch.options, "source_text": "", "generation_count": 0,
            "template_instruction": self.template,
        })
        self.addCleanup(generator.close)
        next(generator)
        next(generator)
        self.batch.cancel.set()
        list(generator)
        self.assertEqual(
            [call.args[0] for call in self.batch.generate.call_args_list],
            [f"scene 1\n\n{self.template}", f"scene 2\n\n{self.template}"],
        )
        self.assertFalse(self.batch.api._batch_generate.__globals__["_BATCH_LOCK"].locked())

    def test_studio_passes_enabled_disabled_and_blank_templates_to_batch(self):
        templates = OptionalTemplateTests()
        templates.setUp()
        for choice, enabled, expected in (
            ("general", True, templates.api._template_request("general")),
            ("general", False, ""),
            ("", True, ""),
            ("general", "false", ""),
        ):
            with self.subTest(choice=choice, enabled=enabled):
                entry = generation_tests.StudioGenerationEntryTests()
                entry.setUp()
                entry.api._studio_generate.__globals__.update(
                    _request_with_template=templates.api._request_with_template,
                    _template_request=templates.api._template_request,
                    _coerce_bool=templates.api._coerce_bool,
                )
                entry.invoke(source_text="first scene\nsecond scene", template_name=choice,
                             template_enabled=enabled)
                options = entry.batch.call_args.kwargs
                self.assertEqual(options["template_instruction"], expected)
                self.assertEqual(options["shared_request"],
                                 templates.api._request_with_template("read by a window", choice, enabled))

    def test_empty_studio_request_preserves_random_topics_with_enabled_template(self):
        for generation_count in (2, 0):
            with self.subTest(generation_count=generation_count):
                batch = generation_tests.GenerationProcessingTests()
                batch.setUp()
                self.addCleanup(batch.doCleanups)
                templates = OptionalTemplateTests()
                templates.setUp()
                sources_api = ui_functions(
                    "_build_inspiration_sources",
                    constants=("_INSPIRATION_TOPIC_POOL", "_INSPIRATION_VARIATION_HINTS",
                               "_KEMONOMIMI_TOPIC_POOL", "_KEMONOMIMI_VARIATION_HINTS"),
                    random=batch.api.random,
                    _parse_batch_sources=lambda value: ([], {}),
                    _normalize_generation_count=int,
                    _source_duplication=lambda sources: (sources, {}),
                    _is_kemonimimi_request=lambda *args: False,
                )
                builder = Mock(wraps=sources_api._build_inspiration_sources)
                batch.api._batch_generate.__globals__["_build_inspiration_sources"] = builder
                entry = generation_tests.StudioGenerationEntryTests()
                entry.setUp()
                entry.api._studio_generate.__globals__.update(
                    _batch_generate=batch.api._batch_generate,
                    _studio_run=lambda generator, *args, **kwargs: generator,
                    _request_with_template=templates.api._request_with_template,
                    _template_request=templates.api._template_request,
                )
                generator = entry.api._studio_generate(**{
                    **entry.options, "request": "", "template_name": "general",
                    "template_enabled": True, "generation_count": generation_count,
                    "topic_pool": "forest", "source_text": "",
                })
                self.addCleanup(generator.close)
                if generation_count:
                    list(generator)
                else:
                    for _ in range(9):
                        next(generator)
                    batch.cancel.set()
                    list(generator)
                self.assertEqual(batch.generate.call_count, generation_count or 9)
                for call in batch.generate.call_args_list:
                    self.assertIn("随机题材：forest", call.args[0])
                    self.assertIn(templates.api._template_request("general"), call.args[0])
                self.assertEqual(builder.call_count, 1 if generation_count else 2)
                self.assertTrue(all(call.args[-1] == "" for call in builder.call_args_list))
                self.assertFalse(batch.api._batch_generate.__globals__["_BATCH_LOCK"].locked())


if __name__ == "__main__":
    unittest.main()
