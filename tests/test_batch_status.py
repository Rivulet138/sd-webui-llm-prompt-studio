"""Batch status messages expose the original failure details."""
import html
import random
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import Mock

from test_queue_regressions import ui_functions


class BatchStatusTests(unittest.TestCase):
    def setUp(self):
        self.error = (
            "连接失败：LLM HTTP 504: 【网络请求异常（非服务端故障）】 "
            "网关诊断: 请求上游接口时网络连接失败或未收到响应回报"
            "（非网关服务端故障，请排查网络或代理）"
        )
        self.generate = Mock(return_value=("", "system", self.error))
        self.cancel = threading.Event()
        self.api = ui_functions(
            "_batch_generate", "_batch_output", "_batch_issue_views", "_batch_issue_key",
            "_safe_error",
            DB=SimpleNamespace(save_prompts_batch=Mock(return_value={
                "inserted": 1, "duplicates": 0, "updated": 3,
            })),
            random=random, html=html, _generate=self.generate,
            _resolve_preset_model=lambda preset, model: (preset, model),
            _normalize_generation_count=int,
            _build_inspiration_sources=lambda *args: (["first request", "second request"], {}),
            _parse_batch_sources=lambda text: ([text], {}),
            _independent_batch_directive=lambda *args, **kwargs: "one image",
            _filtered_cache_updates=lambda *args: ({}, {}),
            _selected_values=lambda values: values or [],
            _BATCH_CANCEL=self.cancel, _BATCH_LOCK=threading.Lock(),
            _BATCH_CONTROL_LOCK=threading.Lock(), _BATCH_CONTEXT=SimpleNamespace(),
            _BATCH_ACTIVE_TASK_ID="", gr=SimpleNamespace(update=lambda **values: values),
        )
        self.options = dict(
            source_text="first request\nsecond request", skip_existing=False, skip_failed=True,
            preset="Danbooru Tags", system_override="", base_model="", safety="SFW",
            nsfw_injection="", user_instruction="", provider="fake", endpoint="local",
            model="fake", api_key="", temperature=1, timeout=30, max_tokens=1024,
            send_temperature=True, remove_bad=False, remove_terms="", shuffle=False,
            spaces=False, max_tags=0, structured_mode="Plain Prompt", region_count=1,
            generation_count=2,
        )

    def run_batch(self, **changes):
        return list(self.api._batch_generate(**{**self.options, **changes}))

    def test_completion_and_progress_show_full_gateway_error(self):
        outputs = self.run_batch()
        for output in outputs:
            self.assertIn(self.error, output[0])
            self.assertNotIn("评分更新", output[0])
        self.assertIn("问题汇总", outputs[-1][0])
        self.assertIn("失败 2", outputs[-1][0])
        self.assertEqual(outputs[-1][5][0]["reason"], self.error)

    def test_stopping_on_failure_displays_error_and_unprocessed_reason(self):
        status = self.run_batch(skip_failed=False)[-1][0]
        self.assertIn("批量任务因错误停止", status)
        self.assertIn(self.error, status)
        self.assertIn("前一项单次请求失败，批量任务已停止", status)
        self.generate.assert_called_once()

    def test_success_keeps_status_free_of_issue_and_score_update_counts(self):
        self.generate.return_value = ("1girl, reading", "system", "生成完成")
        outputs = self.run_batch()
        for output in outputs:
            self.assertNotIn("评分更新", output[0])
            self.assertNotIn("问题汇总", output[0])
        self.assertIn("批量任务完成", outputs[-1][0])
        self.assertIn("失败 0", outputs[-1][0])

    def test_each_failure_is_visible_after_later_success(self):
        self.generate.side_effect = [
            ("", "system", self.error), ("1girl, reading", "system", "生成完成"),
        ]
        status = self.run_batch()[-1][0]
        self.assertIn(self.error, status)
        self.assertIn("失败 1", status)

    def test_distinct_errors_are_both_visible(self):
        self.generate.side_effect = [
            ("", "system", self.error), ("", "system", "LLM HTTP 401: invalid API key"),
        ]
        status = self.run_batch()[-1][0]
        self.assertIn(self.error, status)
        self.assertIn("LLM HTTP 401: invalid API key", status)
        self.assertIn("第 1 项", status)
        self.assertIn("第 2 项", status)

    def test_raised_error_retains_existing_html_escaping(self):
        self.generate.side_effect = RuntimeError("upstream <gateway> & proxy unavailable")
        status = self.run_batch(skip_failed=False)[-1][0]
        self.assertIn("生成失败：upstream &lt;gateway&gt; &amp; proxy unavailable", status)

    def test_cancellation_keeps_preceding_failure_visible(self):
        def generate(*args, **kwargs):
            if self.generate.call_count == 2:
                self.cancel.set()
                return "", "system", "已取消"
            return "", "system", self.error

        self.generate.side_effect = generate
        status = self.run_batch()[-1][0]
        self.assertIn("任务已取消", status)
        self.assertIn(self.error, status)


if __name__ == "__main__":
    unittest.main()
