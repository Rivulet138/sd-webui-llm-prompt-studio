"""Build the full Studio tab and exercise its real Gradio events on temporary data."""

import importlib.util
import json
import socket
import sqlite3
import sys
from collections import Counter
from pathlib import Path
from types import ModuleType, SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
COLLECTOR = ROOT.parent / "sd-webui-png-prompt-collector"


def collector_panel(tmp_path, monkeypatch):
    source = COLLECTOR / "png_prompt_collector/ui.py"
    if not source.is_file():
        return None
    monkeypatch.syspath_prepend(str(COLLECTOR))
    spec = importlib.util.spec_from_file_location("png_prompt_collector._studio_smoke_ui", source)
    ui = importlib.util.module_from_spec(spec)
    modules = ModuleType("modules")
    modules.shared = SimpleNamespace(cmd_opts=SimpleNamespace(hide_ui_dir_config=False))
    with monkeypatch.context() as patches:
        patches.setitem(sys.modules, "modules", modules)
        spec.loader.exec_module(ui)

    def export_fixture(batch):
        path = tmp_path / "collector-export.json"
        path.write_text(json.dumps(batch), encoding="utf-8")
        return str(path)

    monkeypatch.setattr(ui, "export_prompt_batch", export_fixture)
    return ui.create_ui()[0][0]


@pytest.fixture
def studio_demo(tmp_path, monkeypatch):
    gr = pytest.importorskip("gradio")

    monkeypatch.syspath_prepend(str(ROOT / "scripts"))
    import prompt_studio_core as core

    source_db = tmp_path / "ranbooru" / "tag_cache.db"
    lexicon = tmp_path / "wildcards"
    lexicon.mkdir()
    monkeypatch.setattr(core.StudioDB.__init__, "__defaults__", (tmp_path / "studio.db",))
    monkeypatch.setattr(core.CredentialStore.__init__, "__defaults__", (tmp_path / "credentials.json",))
    monkeypatch.setattr(core, "PROCESSED_DB_PATH", tmp_path / "processed.db")
    monkeypatch.setattr(core, "DEFAULT_WILDCARDS", lexicon)
    monkeypatch.setattr(core, "discover_ranbooru_cache", lambda: source_db)
    monkeypatch.setattr(core, "set_prompt_rule_overrides", lambda _: None)
    spec = importlib.util.spec_from_file_location("studio_gradio6_smoke", ROOT / "scripts/prompt_studio_ui.py")
    studio = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, spec.name, studio)
    spec.loader.exec_module(studio)
    # Only stub the optional bridge to Forge's image-generation script.
    monkeypatch.setattr(studio, "_wd14_native_batch_components", lambda: (None, None))
    with gr.Blocks(analytics_enabled=False) as demo:
        studio._PROMPT_TARGETS.update(txt2img=gr.Textbox(elem_id="txt2img_prompt"), img2img=gr.Textbox(elem_id="img2img_prompt"))
    panel, _, _ = studio.on_ui_tabs()[0]
    collector = collector_panel(tmp_path, monkeypatch)
    with demo:
        with gr.Tabs(elem_id="tabs"):
            if collector:
                with gr.Tab("PNG Prompt Collector"):
                    collector.render()
            with gr.Tab("LLM 提示词工作室", elem_id="tab_llm_prompt_studio"):
                panel.render()
    return studio, demo, source_db


@pytest.fixture
def studio_app(studio_demo):
    from fastapi.testclient import TestClient
    from gradio.routes import App

    studio, demo, source_db = studio_demo
    with TestClient(App.create_app(demo)) as client:
        yield studio, client, source_db


def test_full_tab_uses_valid_component_defaults_and_event_references(studio_app, studio_demo):
    _, client, _ = studio_app
    config = client.get("/config").json()
    assert config["version"].startswith("6.")
    blocks = {component["id"]: component for component in config["components"]}
    ids = Counter(c["props"]["elem_id"] for c in blocks.values() if c["props"].get("elem_id"))
    assert all(count == 1 for count in ids.values())
    assert {c["props"]["elem_id"]: c["props"]["max_height"] for c in blocks.values()
            if c["type"] == "dataframe" and (c["props"].get("elem_id") or "").startswith("llm_prompt_studio_")} == {
        "llm_prompt_studio_txt2img_cache_results": 260,
        "llm_prompt_studio_cache_table": 360,
        "llm_prompt_studio_processed_result_table": 360,
    }
    for c in blocks.values():
        props = c["props"]
        if c["type"] in {"dropdown", "radio", "checkboxgroup"} and not props.get("allow_custom_value"):
            value = props.get("value")
            values = [v for _, v in props["choices"]]
            assert all(item in values for item in (value if isinstance(value, list) else [value]) if item is not None)
    for event in config["dependencies"]:
        assert set(event["inputs"] + event["outputs"]) <= blocks.keys()
    password_fields = [c for c in studio_demo[1].blocks.values() if getattr(c, "type", None) == "password"]
    assert len(password_fields) == 3
    assert all(c.do_not_save_to_config and not c.value for c in password_fields)
    assert next(c["props"]["visible"] for c in blocks.values()
                if c["props"].get("elem_id") == "llm_prompt_studio_server_queue_id") == "hidden"


def post_event(client, name, data=(), **extra):
    response = client.post(f"/gradio_api/run/{name}", json={"data": list(data), **extra})
    assert response.status_code == 200, response.text
    return response.json()["data"]


def test_cache_row_click_never_opens_shifted_record(studio_app):
    studio, client, _ = studio_app
    gone = studio.DB.save_prompt("first")
    kept = studio.DB.save_prompt("second")
    studio.DB.delete_prompts([gone])
    session = "cache-editor"
    post_event(client, "_cache_page_update", ["", "全部", "全部", 1], session_hash=session)

    def click(record_id):
        return post_event(
            client, "_select_cache_row_from_view",
            session_hash=session,
            event_data={"index": [0, 4], "value": "preview", "row_value": [1, record_id, "", "", "preview"]},
        )

    assert click(gone)[1:3] == ["", ""]
    assert click(kept)[1:3] == [str(kept), "second"]


def test_ranbooru_import_autodetect_dedupe_and_failed_path_not_saved(studio_app):
    studio, client, source_db = studio_app
    source_db.parent.mkdir()
    with sqlite3.connect(source_db) as conn:
        conn.execute("CREATE TABLE tags (id INTEGER PRIMARY KEY, tags_prompt TEXT, rating TEXT, score INTEGER)")
        conn.executemany("INSERT INTO tags VALUES (?, ?, ?, ?)", [(1, "garden", " Sensitive ", 100), (2, "house", "g", 10)])
    args = ["", "tags", "sfw", 0, 1, "NoobAI Tags", "NoobAI", "Krea 2 Natural", "Krea 2", "", "全部", "全部"]
    message = post_event(client, "_sync_ranbooru_link", args)[0]
    assert "新增 1" in message and "1 / 2" in message
    assert "已有 1" in post_event(client, "_sync_ranbooru_link", args)[0]
    assert [r["prompt"] for r in studio.DB.list_prompts()] == ["garden"]
    args[0] = str(source_db.parent / "missing.db")
    assert "同步失败" in post_event(client, "_sync_ranbooru_link", args)[0]
    assert studio.DB.get_setting("ranbooru_link_v1")["database_path"] == str(source_db)


def test_edge_cache_and_result_editing(studio_demo, monkeypatch, tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    studio, demo, _ = studio_demo
    for variable in ("NO_PROXY", "no_proxy"):
        monkeypatch.setenv(variable, "127.0.0.1,localhost,::1")
    cache_id = studio.DB.save_prompt("red garden")
    result_id = studio.RESULT_DB.save_prompt("blue garden")
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
    # Use a native tab and real WebUI extension CSS and JS, but no live Forge or model.
    javascript = "\n".join(path.read_text(encoding="utf-8") for path in sorted((ROOT / "javascript").glob("*.js")))
    collector = COLLECTOR / "javascript/png_prompt_collector.js"
    if not collector.is_file():
        pytest.skip("PNG Prompt Collector is not installed")
    javascript += "\n" + collector.read_text(encoding="utf-8")
    from PIL import Image, PngImagePlugin

    image = tmp_path / "fixture.png"
    metadata = PngImagePlugin.PngInfo()
    metadata.add_text("parameters", "fixture prompt\nNegative prompt: blurry\nSteps: 12, Seed: 42")
    Image.new("RGB", (16, 16), "blue").save(image, pnginfo=metadata)
    try:
        _, url, _ = demo.launch(
            server_name="127.0.0.1", server_port=port, prevent_thread_lock=True, quiet=True, ssr_mode=False,
            css="\n".join((path / "style.css").read_text(encoding="utf-8") for path in [ROOT, COLLECTOR]),
            head=f"<script>{javascript}</script>",
        )
        with playwright.sync_playwright() as runner, runner.chromium.launch(channel="msedge") as browser:
            page = browser.new_page()
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.goto(url, wait_until="domcontentloaded")
            page.locator('#ppc_uploads input[type="file"]').set_input_files(image)
            page.locator("#ppc_collect").click()
            playwright.expect(page.locator("#ppc_prompt_records")).to_contain_text("fixture prompt")
            page.locator("#ppc_send_to_llm").click()
            playwright.expect(page.locator("#llm_prompt_studio_png_batch_status")).to_contain_text("新增 1")
            page.locator("#llm_prompt_studio_png_collector_pull").click(timeout=5000)
            playwright.expect(page.locator("#llm_prompt_studio_png_batch_status")).to_contain_text("已有 1")
            assert studio.DB.count_prompts("fixture prompt") == 1
            page.get_by_role("tab", name="缓存").click()
            page.get_by_placeholder("按提示词内容搜索").fill("garden")
            page.get_by_role("button", name="应用筛选").click()
            cache_cell = page.locator("#llm_prompt_studio_cache_table").get_by_test_id("cell-0-4")
            playwright.expect(cache_cell).to_contain_text("red garden")
            cache_cell.click()
            playwright.expect(page.get_by_label("提示词", exact=True)).to_have_value("red garden")
            page.get_by_text("批量管理", exact=True).filter(visible=True).click()
            page.get_by_label("查找 Prompt", exact=True).filter(visible=True).fill("red")
            page.get_by_label("写入内容", exact=True).filter(visible=True).fill("pink")
            page.get_by_role("button", name="批量编辑", exact=True).click()
            playwright.expect(cache_cell).to_contain_text("pink garden")
            assert studio.DB.get_prompt(cache_id)["prompt"] == "pink garden"

            page.get_by_role("tab", name="处理结果库").click()
            result_cell = page.locator("#llm_prompt_studio_processed_result_table").get_by_test_id("cell-0-4")
            playwright.expect(result_cell).to_contain_text("blue garden")
            result_cell.click()
            playwright.expect(page.get_by_label("当前结果全文", exact=True)).to_have_value("blue garden")
            page.locator("#txt2img_prompt textarea").fill("existing  ")
            page.get_by_role("button", name="追加到 txt2img").click()
            playwright.expect(page.locator("#txt2img_prompt textarea")).to_have_value("existing  \nblue garden")
            page.get_by_text("批量管理", exact=True).filter(visible=True).click()
            page.get_by_label("查找 Prompt", exact=True).filter(visible=True).fill("blue")
            page.get_by_label("写入内容", exact=True).filter(visible=True).fill("green")
            page.locator("#llm_prompt_studio_processed_result_manage_apply").click()
            playwright.expect(result_cell).to_contain_text("green garden")
            assert studio.RESULT_DB.get_prompt(result_id)["prompt"] == "green garden"
            assert not errors
    finally:
        demo.close()
