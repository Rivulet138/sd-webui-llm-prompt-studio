"""Fixed generation text survives normalization, persistence, queueing, and retries."""
import json
from pathlib import Path
import threading
import unittest

import test_generation_processing as generation_tests
import test_prompt_review_fixes as review_tests
from test_queue_regressions import ui_functions
from prompt_studio_core import regional_format, remove_prompt_overlap


class FixedPromptGenerationTests(unittest.TestCase):
    def setUp(self):
        self.batch = generation_tests.GenerationProcessingTests()
        self.batch.setUp()
        self.addCleanup(self.batch.doCleanups)
        self.namespace = self.batch.api._batch_generate.__globals__
        self.namespace["regional_format"] = regional_format
        self.fixed = "  (blue_eyes:1.35), <lora:foxStyle:0.80>, 1girl\n  "
        self.delta = "reading, by_window, sunlight"
        self.batch.generate.return_value = (self.expected(), "system", "完成")
        self.options = {
            **self.batch.options, "preset": "Danbooru Tags",
            "base_model": "Auto / checkpoint default", "base_prompt": self.fixed,
        }

    def generate(self, **changes):
        return list(self.batch.api._batch_generate(**{**self.options, **changes}))

    def expected(self, separator=", "):
        return self.fixed + separator + self.delta

    def test_locked_text_is_exact_prefix_in_preview_and_raw_cache(self):
        outputs = self.generate()
        self.assertEqual(outputs[-1][6]["value"][0][2], self.expected())
        self.assertEqual(self.batch.raw_db.list_prompts()[0]["prompt"], self.expected())
        call = self.batch.generate.call_args
        self.assertIn("FIXED PROMPT (SOURCE CONTEXT):\n" + self.fixed, call.args[0])
        self.assertIn("INLINE VARIATION REQUEST:", call.args[0])
        self.assertFalse(call.kwargs["inline_delta"])
        self.assertEqual(call.args[21], "Plain Prompt")

    def test_model_response_is_composed_without_code_level_overlap_removal(self):
        echoed = self.fixed + ", " + self.delta
        self.batch.generate.return_value = (echoed, "system", "完成")
        outputs = self.generate()
        expected = self.fixed + ", " + self.delta
        self.assertEqual(outputs[-1][6]["value"][0][2], expected)
        self.assertEqual(self.batch.raw_db.list_prompts()[0]["prompt"], expected)

    def test_natural_model_result_is_used_as_the_complete_prompt(self):
        fixed = "A girl reading beside a window."
        delta = "She smiles in the soft daylight."
        self.batch.generate.return_value = (fixed + " " + delta, "system", "完成")
        outputs = self.generate(preset="Krea 2 Natural", base_prompt=fixed)
        self.assertEqual(outputs[-1][6]["value"][0][2], fixed + " " + delta)

    def test_weighted_fixed_tag_alias_is_left_for_the_llm_to_resolve(self):
        fixed = "(blue_eyes:1.35), 1girl"
        self.batch.generate.return_value = ("blue_eyes, 1girl, smiling", "system", "完成")
        outputs = self.generate(base_prompt=fixed)
        self.assertEqual(outputs[-1][6]["value"][0][2], "blue_eyes, 1girl, smiling")

    def test_result_library_receives_same_combined_prompt(self):
        outputs = self.generate(destination="processed_cache")
        self.assertEqual(self.batch.result_db.list_prompts()[0]["prompt"], self.expected())
        self.assertEqual(outputs[-1][6]["value"][0][2], self.expected())
        self.assertEqual(self.batch.raw_db.count_prompts(), 0)

    def test_natural_prompt_uses_the_model_complete_result_without_code_joining(self):
        complete = "A girl with blue eyes reads beside a window in soft daylight."
        self.batch.generate.return_value = (complete, "system", "完成")
        outputs = self.generate(preset="Krea 2 Natural", base_model="Krea 2")
        self.assertEqual(outputs[-1][6]["value"][0][2], complete)

    def test_finite_queue_and_preview_receive_exact_combined_prompt(self):
        generator = self.batch.api._batch_generate(**self.options, destination="queue")
        outputs = list(self.batch.api._studio_result_stream(generator, "queue", {}, threading.Event()))
        self.assertEqual(self.batch.enqueue.call_args.args[0]["requests"], [self.expected()])
        self.assertEqual(outputs[-1][7], self.expected())

    def test_continuous_queue_receives_exact_combined_prompt(self):
        generator = self.batch.api._batch_generate(**self.options, destination="queue")
        outputs = list(self.batch.api._studio_continuous_result_stream(
            generator, "queue", {}, threading.Event()))
        self.assertEqual(self.batch.enqueue.call_args.args[0]["requests"], [self.expected()])
        self.assertEqual(outputs[-1][7], self.expected())

    def test_infinite_generation_preserves_fixed_text_for_each_result(self):
        options = {**self.options, "generation_count": 0}
        generator = self.batch.api._batch_generate(**options)
        try:
            for _ in range(2):
                output = next(generator)
                self.assertEqual(output[6]["value"][-1][2], self.expected())
        finally:
            generator.close()
        self.assertEqual(self.batch.raw_db.count_prompts(), 2)

    def test_disabled_lock_allows_full_generation(self):
        self.batch.generate.return_value = (self.delta, "system", "完成")
        outputs = self.generate(lock_known=False)
        self.assertEqual(outputs[-1][6]["value"][0][2], self.delta)
        self.assertFalse(self.batch.generate.call_args.kwargs.get("inline_delta", False))

    def test_blank_fixed_prompt_uses_full_generation(self):
        self.batch.generate.return_value = (self.delta, "system", "完成")
        outputs = self.generate(base_prompt=" \n ")
        self.assertEqual(outputs[-1][6]["value"][0][2], self.delta)
        self.assertFalse(self.batch.generate.call_args.kwargs.get("inline_delta", False))

    def test_regional_json_wraps_combined_prompt_after_generation(self):
        outputs = self.generate(structured_mode="Regional JSON", region_count=2)
        result = outputs[-1][6]["value"][0][2]
        decoded = json.loads(result)
        self.assertEqual(decoded["base_prompt"], self.expected())
        self.assertTrue(all(region["prompt"] == self.expected() for region in decoded["regions"]))
        self.assertEqual(self.batch.generate.call_args.args[21], "Plain Prompt")
        self.assertEqual(self.batch.raw_db.list_prompts()[0]["prompt"], result)

    def test_diversity_history_contains_supplement_only(self):
        histories = []

        def generate(*args, **kwargs):
            histories.append(list(self.namespace["_BATCH_CONTEXT"].history))
            return self.delta, "system", "完成"

        self.batch.generate.side_effect = generate
        self.namespace["_build_inspiration_sources"] = lambda *args: (["first", "second"], {})
        self.generate()
        self.assertEqual(histories, [])

    def test_real_postprocessing_changes_only_supplement(self):
        api, calls = review_tests.PromptReviewFixTests().generation_api(
            "blue_eyes, watermark, <lora:foxStyle:0.80>, reading")
        api._generate.__globals__["_BATCH_CONTEXT"] = self.namespace["_BATCH_CONTEXT"]
        self.namespace["_generate"] = api._generate
        fixed = "  (blue_eyes:1.350), watermark, <lora:foxStyle:0.80>  "
        outputs = self.generate(
            base_prompt=fixed, remove_bad=True, remove_terms="watermark, blue_eyes",
            shuffle=True, spaces=True, max_tags=1,
        )
        result = outputs[-1][6]["value"][0][2]
        self.assertEqual(result, "<lora:foxStyle:0.80>, reading")
        self.assertEqual(self.batch.raw_db.list_prompts()[0]["prompt"], result)
        self.assertEqual(len(calls), 1)

    def test_failed_retry_reuses_fixed_text_and_result_destination(self):
        self.batch.generate.return_value = ("", "system", "生成失败")
        outputs = self.generate(destination="processed_cache")
        issues = outputs[-1][5]
        self.assertEqual(issues[0]["base_prompt"], self.fixed)
        self.assertTrue(issues[0]["lock_known"])
        self.assertEqual(issues[0]["destination"], "processed_cache")
        self.batch.generate.return_value = (self.expected(), "system", "完成")
        api = ui_functions(
            "_retry_batch_issues", "_batch_issue_key",
            _batch_generate=self.batch.api._batch_generate,
            _batch_output=self.namespace["_batch_output"],
            _selected_values=lambda values: values,
            gr=self.namespace["gr"],
        )
        retry_options = {key: value for key, value in self.options.items() if key not in {
            "source_text", "skip_existing", "generation_count", "base_prompt",
        }}
        retried = list(api._retry_batch_issues(
            selected_sources=[issues[0]["source"]], issue_records=issues, **retry_options))
        self.assertEqual(retried[-1][6]["value"][0][2], self.expected())
        self.assertEqual(self.batch.result_db.list_prompts()[0]["prompt"], self.expected())
        self.assertEqual(self.batch.raw_db.count_prompts(), 0)

    def test_checkbox_names_original_text_preservation(self):
        source = (Path(__file__).resolve().parents[1] / "scripts/prompt_studio_ui.py").read_text(encoding="utf-8")
        self.assertIn('label="原样保留固定 Prompt", value=True', source)

    def test_direct_queue_preparation_preserves_raw_request(self):
        api = ui_functions("_coerce_bool", "_server_queue_prepare_prompt")
        request = "  # Base Prompt\n" + self.expected() + "\n  "
        prompt, _status, direct = api._server_queue_prepare_prompt(
            {"request": request}, {"direct_prompt": True}, [], set(), threading.Event())
        self.assertEqual(prompt, request)
        self.assertTrue(direct)

    def test_direct_queue_preparation_rejects_whitespace_only_request(self):
        api = ui_functions("_coerce_bool", "_server_queue_prepare_prompt")
        with self.assertRaisesRegex(RuntimeError, "Prompt 为空"):
            api._server_queue_prepare_prompt(
                {"request": " \n\t "}, {"direct_prompt": True}, [], set(), threading.Event())

    def test_direct_enqueue_preserves_markdown_header_and_whitespace_through_database(self):
        workflow = dict(self.options)
        api = ui_functions(
            "_coerce_bool", "_enqueue_server_queue", "_server_queue_prepare_prompt",
            DB=self.batch.raw_db,
            _workflow_settings=lambda: workflow,
            _connection_settings=lambda: self.options,
            _ensure_server_queue_worker=lambda: None,
            _SERVER_QUEUE_WAKE=threading.Event(),
            _server_queue_snapshot=lambda batch_id: {"batch_id": batch_id},
        )
        request = "  # Base Prompt\n" + self.expected() + "\n  "
        result = api._enqueue_server_queue({
            "requests": [request], "target": "txt2img", "config": {"direct_prompt": True},
        })
        self.assertEqual(result["queued"], 1)
        job = self.batch.raw_db.claim_server_queue_job()
        self.assertEqual(job["request"], request)
        prompt, _status, direct = api._server_queue_prepare_prompt(
            job, job["config"], [], set(), threading.Event())
        self.assertEqual(prompt, request)
        self.assertTrue(direct)


if __name__ == "__main__":
    unittest.main()


class PromptOverlapContractTests(unittest.TestCase):
    def test_shared_overlap_cases(self):
        cases = json.loads(Path(__file__).with_name("prompt_overlap_cases.json").read_text(encoding="utf-8"))
        for case in cases:
            with self.subTest(case=case["name"]):
                self.assertEqual(remove_prompt_overlap(case["source"], case["generated"]), case["expected"])


class NativePromptCompositionTests(unittest.TestCase):
    def test_append_preserves_full_cached_prompt_without_backend_overlap_cleanup(self):
        from prompt_studio_native_cache import merge_prompt
        for mode, expected in [('append_end', 'masterpiece, masterpiece, cat'), ('append_start', 'masterpiece, cat, masterpiece')]:
            self.assertEqual(merge_prompt('masterpiece', 'masterpiece, cat', mode, ''), expected)
            self.assertEqual(merge_prompt('masterpiece', 'masterpiece', mode, ''), 'masterpiece, masterpiece')

    def test_marker_replaces_every_occurrence_literally(self):
        from prompt_studio_native_cache import merge_prompt
        self.assertEqual(merge_prompt('masterpiece, {{LLM}} / {{LLM}}', 'masterpiece, $& cat', 'marker', ''),
                         'masterpiece, masterpiece, $& cat / masterpiece, $& cat')
        self.assertEqual(merge_prompt('{{LLM}} / {{LLM}}', '', 'marker', ''), ' / ')
        self.assertEqual(merge_prompt('cat', 'cat, cat', 'replace', ''), 'cat, cat')
        with self.assertRaises(ValueError):
            merge_prompt('cat', 'dog', 'marker', '')
