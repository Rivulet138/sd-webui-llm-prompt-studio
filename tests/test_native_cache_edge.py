"""Exercise Studio cache jobs through Forge's actual Generate JS and Gradio."""

import json
import re
import socket
import sys
from pathlib import Path
from types import ModuleType, SimpleNamespace

import pytest
from test_gradio6_workspace import studio_demo  # noqa: F401

STUDIO = Path(__file__).resolve().parents[1]
FORGE = STUDIO.parents[1]


@pytest.mark.parametrize("slot", ("txt2img", "img2img"))
def test_cache_claim_reaches_native_generate(studio_demo, monkeypatch, slot):  # noqa: F811
    gr = pytest.importorskip("gradio")
    playwright = pytest.importorskip("playwright.sync_api")
    if not (FORGE / "javascript/ui.js").is_file():
        pytest.skip("Forge checkout required")

    studio, _, _ = studio_demo
    source = "cache" if slot == "txt2img" else "processed_cache"
    database = studio.DB if source == "cache" else studio.RESULT_DB
    studio._native_cache_state(slot, {"source": source, "cache_enabled": True})
    modules = ModuleType("modules")
    modules.shared = SimpleNamespace(cmd_opts=SimpleNamespace())
    monkeypatch.setitem(sys.modules, "modules", modules)
    for variable in ("NO_PROXY", "no_proxy"):
        monkeypatch.setenv(variable, "127.0.0.1,localhost,::1")

    processing_class = type("Processing" + slot, (), {})
    submissions = []

    def receive(task, *args):
        mode, values = (args[0], args[1:]) if slot == "img2img" else (None, args)
        positive, negative, batch_count, batch_size, width = values
        p = processing_class()
        p.prompt, p.negative_prompt = positive, negative
        p.batch_size, p.n_iter = batch_size, batch_count
        studio.prepare_native_cache_processing(p)
        token = studio.apply_native_cache_context(p)
        assert token
        payload = dict(task=task, positive=p.all_prompts, negative=p.negative_prompt,
                       mode=mode, width=width, batch_size=batch_size)
        submissions.append(payload)
        return json.dumps(payload)

    with gr.Blocks(analytics_enabled=False) as demo:
        with gr.Row(elem_id=f"{slot}_generate_box"):
            generate = gr.Button("Generate", elem_id=f"{slot}_generate")
        dummy = gr.Textbox(visible="hidden")
        mode = [gr.Number(4)] if slot == "img2img" else []
        prompt = gr.Textbox("base prompt", elem_id=f"{slot}_prompt")
        negative = gr.Textbox("original negative", elem_id=f"{slot}_neg_prompt")
        count = gr.Slider(1, 4, value=1, step=1, elem_id=f"{slot}_batch_count")
        size = gr.Slider(1, 4, value=2, step=1, elem_id=f"{slot}_batch_size")
        width = gr.Number(768)
        output = gr.Textbox(elem_id="backend_received")
        studio._create_inline_panel(slot, prompt)
        generate.click(
            receive, [dummy, *mode, prompt, negative, count, size, width], output,
            js="submit" if slot == "txt2img" else "submit_img2img",
        )

    javascript = "\n".join(
        (FORGE / path).read_text(encoding="utf-8")
        for path in ("script.js", "javascript/localStorage.js", "javascript/progressbar.js", "javascript/ui.js")
    )
    javascript += "\n" + (STUDIO / "javascript/llm_prompt_studio_auto_loop.js").read_text(encoding="utf-8")
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
    try:
        app, url, _ = demo.launch(
            server_name="127.0.0.1", server_port=port, prevent_thread_lock=True,
            quiet=True, ssr_mode=False,
        )
        studio.on_app_started(demo, app)
        with playwright.sync_playwright() as runner, runner.chromium.launch(channel="msedge") as browser:
            page = browser.new_page()
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))

            def load_forge_scripts(route):
                response = route.fetch()
                # Forge adds its core scripts before DOMContentLoaded, not via
                # Gradio's dynamically injected Blocks head.
                html = response.text().replace("</head>", f"<script>{javascript}</script></head>", 1)
                route.fulfill(response=response, body=html)

            page.route(url, load_forge_scripts)
            page.goto(url, wait_until="domcontentloaded")
            page.locator(f"#llm_prompt_studio_{slot}_inline_batch > button.label-wrap").click(timeout=8000)
            assert not errors, errors
            playwright.expect(page.locator(f"#{slot}_generate")).to_have_attribute(
                "data-llm-prompt-studio-native-cache", "true",
            )
            playwright.expect(page.get_by_role("checkbox", name="启用缓存注入")).to_be_checked()
            source_name = "原始缓存库" if source == "cache" else "处理结果库"
            playwright.expect(page.get_by_role("radio", name=source_name)).to_be_checked()
            # A rejected prepare must not submit, move the cursor, or wedge
            # the Forge button until its 30-second preparation timeout.
            page.locator(f"#{slot}_generate").click()
            status = page.locator(f"#llm_prompt_studio_{slot}_inline_loop_status")
            playwright.expect(status).to_contain_text("缓存 Prompt 注入未执行")
            assert submissions == []
            assert studio.DB.get_native_cache_cursor(slot, source) is None
            database.save_prompt("red garden")
            second = database.save_prompt("blue garden")

            page.locator(f"#{slot}_generate").click()
            playwright.expect(page.locator("#backend_received textarea")).to_have_value(
                re.compile("red garden"), timeout=8000,
            )
            playwright.expect(page.locator(f"#{slot}_prompt textarea")).to_have_value("base prompt")
            assert len(submissions) == 1
            received = submissions[0]
            assert received.pop("task").startswith("task(")
            assert received == {
                "positive": ["base prompt, red garden", "base prompt, blue garden"],
                "negative": "original negative",
                "mode": 4 if slot == "img2img" else None, "width": 768, "batch_size": 2,
            }
            assert studio.DB.get_native_cache_cursor(slot, source) == second
            assert not errors, errors
    finally:
        demo.close()
