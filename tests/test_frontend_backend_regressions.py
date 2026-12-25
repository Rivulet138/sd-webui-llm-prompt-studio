"""Regressions for live model selections and Forge queue parameter delivery."""
import threading
import unittest
from unittest.mock import Mock

import test_model_preset_selection as model_tests
import test_queue_regressions as queue_tests


class LiveModelSelectionTests(unittest.TestCase):
    def api(self):
        base = model_tests.ModelPresetSelectionTests().ui(
            {"preset": "Pony / Illustrious Tags", "base_model": "Pony / Illustrious"})
        inline = Mock(return_value=("prompt", "system", "ok"))
        auto = Mock(return_value=("prompt", "system", "ok"))
        profiles = Mock(return_value=("supplement", "supplement"))
        api = queue_tests.ui_functions(
            "_api_inline_generate", "_api_auto_loop_generate",
            _canonical_preset=base._canonical_preset,
            _canonical_base_model=base._canonical_base_model,
            _resolve_preset_model=base._resolve_preset_model,
            _workflow_settings=base._workflow_settings,
            _connection_settings=lambda: dict(provider="fake", endpoint="local", model="fake",
                temperature=0, timeout=90, max_tokens=1000, send_temperature=False),
            PRESETS=model_tests.core.PRESETS,
            MODEL_PRESET_GUIDANCE=model_tests.core.MODEL_PRESET_GUIDANCE,
            _INLINE_CANCEL_EVENTS={"txt2img": threading.Event()},
            _INLINE_REQUEST_LOCKS={"txt2img": threading.Lock()},
            _INLINE_REQUEST_CONTROL_LOCK=threading.Lock(),
            _INLINE_ACTIVE_REQUEST_IDS={},
            _inline_request_event=lambda *args: threading.Event(),
            _release_inline_request=Mock(), _load_system_prompt_profile=profiles,
            _inline_generate=inline, _generate_auto_loop=auto,
            _coerce_bool=lambda value, default: default if value is None else bool(value),
        )
        return api, inline, auto, profiles, base.MODEL_PRESET_SELECTIONS

    def test_current_combined_selector_overrides_stale_legacy_values(self):
        api, inline, auto, profiles, selections = self.api()
        for selection, expected in selections.items():
            payload = dict(request="one cat", model_preset=selection,
                           preset="Danbooru Tags", base_model="Pony / Illustrious")
            with self.subTest(selection=selection, entry="inline"):
                api._api_inline_generate({**payload, "slot": "txt2img"})
                self.assertEqual((inline.call_args.args[2], inline.call_args.args[4]), expected)
                profiles.assert_called_with(*expected)
            with self.subTest(selection=selection, entry="auto"):
                api._api_auto_loop_generate(payload)
                self.assertEqual((auto.call_args.args[1], auto.call_args.args[3]), expected)
                profiles.assert_called_with(*expected)

    def test_localized_current_choice_and_saved_legacy_choice(self):
        api, inline, auto, _, _ = self.api()
        for callback, mock, extra, indexes in (
            (api._api_inline_generate, inline, {"slot": "txt2img"}, (2, 4)),
            (api._api_auto_loop_generate, auto, {}, (1, 3)),
        ):
            for payload, expected in (
                ({"model_preset": "自然语言"}, ("Natural Language", "")),
                ({"model_preset": "Danbooru + 自然语言"}, ("Danbooru + Natural", "")),
                ({"preset": "Anima Tags", "base_model": "Anima"}, ("Anima Tags", "Anima")),
                ({}, ("Pony / Illustrious Tags", "Pony / Illustrious")),
            ):
                with self.subTest(payload=payload, callback=callback.__name__):
                    callback({**payload, **extra})
                    self.assertEqual(tuple(mock.call_args.args[index] for index in indexes), expected)

    def test_inline_api_separates_clean_delta_from_final_prompt(self):
        api, inline, _auto, _profiles, _selections = self.api()
        fixed = "1girl, blue_eyes, <lora:foxStyle:0.8>"
        inline.return_value = (fixed + ", reading, by_window", "system", "ok")
        result = api._api_inline_generate({
            "slot": "txt2img", "request": "read by a window", "source_tags": fixed,
        })
        self.assertEqual(result["fixed_prompt"], fixed)
        self.assertEqual(result["prompt"], fixed + ", reading, by_window")
        self.assertEqual(result["delta"], "reading, by_window")
        self.assertEqual(result["final_prompt"], fixed + ", reading, by_window")

    def test_natural_inline_api_returns_complete_model_result_for_replacement(self):
        api, inline, _auto, _profiles, _selections = self.api()
        fixed = "The girl has blue eyes."
        complete = "Her eyes are blue while she reads beside a window."
        inline.return_value = (complete, "system", "ok")
        result = api._api_inline_generate({
            "slot": "txt2img", "request": "read beside a window",
            "source_tags": fixed, "model_preset": "Krea 2 Natural",
        })
        self.assertEqual(result["fixed_prompt"], fixed)
        self.assertIsNone(result["delta"])
        self.assertEqual(result["prompt"], complete)
        self.assertEqual(result["final_prompt"], complete)
        self.assertEqual(result["output_mode"], "replace")

    def test_inline_api_keeps_fixed_prompt_when_semantic_delta_is_empty(self):
        api, inline, _auto, _profiles, _selections = self.api()
        fixed = "1girl, blue_eyes, <lora:foxStyle:0.8>"
        inline.return_value = ("", "system", "ok")
        result = api._api_inline_generate({
            "slot": "txt2img", "request": "show the character", "source_tags": fixed,
        })
        self.assertEqual(result["fixed_prompt"], fixed)
        self.assertEqual(result["delta"], "")
        self.assertEqual(result["final_prompt"], fixed)

    def test_inline_api_does_not_lock_fixed_text_when_template_disables_preservation(self):
        api, inline, _auto, _profiles, _selections = self.api()
        api._api_inline_generate.__globals__["_template_preserves_fixed_prompt"] = lambda *_args: False
        api._api_inline_generate.__globals__["_request_with_template"] = lambda request, *_args: request
        inline.return_value = ("a red-haired girl reading", "system", "ok")
        result = api._api_inline_generate({
            "slot": "txt2img", "request": "a girl reading", "source_tags": "1girl, blue_eyes",
            "template_enabled": True, "template": "custom:free",
        })
        self.assertEqual(result["fixed_prompt"], "")
        self.assertEqual(result["delta"], "a red-haired girl reading")
        self.assertEqual(result["prompt"], "a red-haired girl reading")
        self.assertEqual(result["final_prompt"], "a red-haired girl reading")

    def test_invalid_combined_selection_is_reported(self):
        api, _, _, _, _ = self.api()
        with self.assertRaisesRegex(ValueError, "Unsupported prompt preset"):
            api._api_inline_generate({"slot": "txt2img", "model_preset": "invalid"})
        with self.assertRaisesRegex(ValueError, "Unsupported prompt preset"):
            api._api_auto_loop_generate({"model_preset": "invalid"})


class ForgeParameterDeliveryTests(unittest.TestCase):
    def setUp(self):
        queue_tests.RenderCancellationTests.setUp(self)

    def test_scheduler_styles_and_independent_hires_settings_reach_forge(self):
        settings = dict(
            scheduler="Karras", styles=["Illustration", "Warm"], enable_hr=True,
            hr_checkpoint_name="second.safetensors", hr_additional_modules=["vae.safetensors"],
            hr_sampler_name="DPM++ 2M", hr_scheduler="Exponential",
            hr_prompt="detailed cat", hr_negative_prompt="blur", hr_second_pass_steps=12,
        )
        self.api._server_render_prompt("cat", "txt2img", "job", {"generation_settings": settings})
        received = self.processing.StableDiffusionProcessingTxt2Img.call_args.kwargs
        for key, value in settings.items():
            with self.subTest(parameter=key):
                self.assertEqual(received[key], value)

    def test_same_as_first_pass_choices_use_host_sentinels(self):
        settings = dict(hr_checkpoint_name="Use same checkpoint",
                        hr_sampler_name="Use same sampler", hr_scheduler="Use same scheduler",
                        hr_additional_modules=["Use same choices"])
        self.api._server_render_prompt("cat", "txt2img", "job", {"generation_settings": settings})
        received = self.processing.StableDiffusionProcessingTxt2Img.call_args.kwargs
        for key in ("hr_checkpoint_name", "hr_sampler_name", "hr_scheduler"):
            self.assertIsNone(received[key])
        self.assertEqual(received["hr_additional_modules"], ["Use same choices"])

    def test_global_sample_directory_takes_effect(self):
        self.shared.opts.outdir_samples = "global-samples"
        self.shared.opts.outdir_txt2img_samples = "txt2img-samples"
        self.shared.opts.outdir_grids = "global-grids"
        self.api._server_render_prompt("cat", "txt2img", "job")
        received = self.processing.StableDiffusionProcessingTxt2Img.call_args.kwargs
        self.assertEqual(received["outpath_samples"], "global-samples")
        self.assertEqual(received["outpath_grids"], "global-grids")


if __name__ == "__main__":
    unittest.main()
