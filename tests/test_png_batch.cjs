"use strict";
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const { test } = require("node:test");

const source = fs.readFileSync(path.join(__dirname, "../javascript/llm_prompt_studio_png_batch.js"), "utf8");

test("opening the import workspace follows lazily mounted Gradio tabs and opens the accordion", async () => {
    const mounted = new Map();
    const observed = new Set();
    const clicks = [];
    let open = false;
    let scrolled = 0;
    class MutationObserver {
        constructor(callback) { this.callback = callback; }
        observe() { observed.add(this); }
        disconnect() { observed.delete(this); }
    }
    const mount = (selector, node) => queueMicrotask(() => {
        mounted.set(selector, node);
        for (const observer of observed) observer.callback();
    });
    const tab = (label, click) => ({ textContent: label, getAttribute: () => null, click });
    const tabs = control => ({
        querySelectorAll: selector => selector === 'button[role="tab"]' ? [control]
            : [tab(control.textContent, () => assert.fail("clicked Gradio's sizing button")), control],
    });
    const content = {};
    const control = { getClientRects: () => open ? [{}] : [] };
    const header = {
        click: () => { clicks.push("accordion"); open = !open; },
    };
    const panel = {
        querySelector: selector => ({
            ":scope > button.label-wrap": header,
            ':scope > [data-testid="accordion-content"]': content,
            "#llm_prompt_studio_png_collector_pull": control,
        })[selector] ?? null,
        scrollIntoView: () => { scrolled += 1; },
    };
    const cache = tab("缓存", () => {
        clicks.push("cache");
        mount("#llm_prompt_studio_png_batch_tab", panel);
    });
    mounted.set("#tabs", tabs(tab("LLM 提示词工作室", () => {
        clicks.push("studio");
        mount("#llm_prompt_studio_main_tabs", tabs(cache));
    })));
    const document = { querySelector: selector => mounted.get(selector) ?? null };
    const window = {
        setTimeout,
        clearTimeout,
        requestAnimationFrame: callback => queueMicrotask(callback),
        getComputedStyle: element => {
            assert.equal(element, content);
            return { display: open ? "block" : "none" };
        },
    };
    vm.runInNewContext(source, { window, document, MutationObserver });
    await window.llmPromptStudioPngBatch.openWorkspace();
    assert.deepEqual(clicks, ["studio", "cache", "accordion"]);
    mount("#tabs", tabs({textContent: "LLM 提示词工作室", getAttribute: key => key === "aria-selected" ? "true" : null}));
    mount("#llm_prompt_studio_main_tabs", tabs({textContent: "缓存", getAttribute: key => key === "aria-selected" ? "true" : null}));
    await Promise.resolve();
    await window.llmPromptStudioPngBatch.openWorkspace();
    assert.deepEqual(clicks, ["studio", "cache", "accordion"]);
    assert.equal(scrolled, 2);
    assert.equal(observed.size, 0);
});
