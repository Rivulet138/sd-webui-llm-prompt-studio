(function () {
    "use strict";

    function root() {
        return typeof gradioApp === "function" ? gradioApp() : document;
    }

    function escapeHtml(value) {
        return String(value ?? "")
            .replace(/&/g, "&amp;")
            .replace(/</g, "&lt;")
            .replace(/>/g, "&gt;")
            .replace(/\"/g, "&quot;")
            .replace(/'/g, "&#39;");
    }

    function status(kind, headline, detail) {
        const safeKind = ["success", "warning", "error"].includes(kind) ? kind : "warning";
        return `<div class="lps-status lps-status--${safeKind}" role="status" aria-live="polite"><strong>${escapeHtml(headline)}</strong>${detail ? `<span>${escapeHtml(detail)}</span>` : ""}</div>`;
    }

    function setValue(input, value) {
        const prototype = input instanceof HTMLTextAreaElement
            ? HTMLTextAreaElement.prototype
            : HTMLInputElement.prototype;
        const setter = Object.getOwnPropertyDescriptor(prototype, "value")?.set;
        if (setter) setter.call(input, value);
        else input.value = value;
        input.dispatchEvent(new Event("input", { bubbles: true }));
        input.dispatchEvent(new Event("change", { bubbles: true }));
    }

    function componentInput(id) {
        const host = root().querySelector(`#${id}`);
        if (!host) return null;
        return host.matches("textarea, input") ? host : host.querySelector("textarea, input");
    }

    function componentValue(id) {
        const host = root().querySelector(`#${id}`);
        if (!host) return null;
        const input = componentInput(id);
        const raw = input?.value ?? host.querySelector("pre, code")?.textContent ?? "";
        if (!String(raw).trim()) return null;
        try {
            return JSON.parse(raw);
        } catch (_error) {
            return null;
        }
    }

    function openWorkspace() {
        const scope = root();
        function activate(container, panelId, label) {
            const buttons = Array.from(container?.querySelectorAll('button') || []);
            const button = buttons.find(item => (item.getAttribute('aria-controls') || '').split(/\s+/).includes(panelId))
                || buttons.find(item => item.textContent.trim() === label);
            button?.click();
        }
        activate(scope.querySelector('#tabs'), 'tab_llm_prompt_studio', 'LLM 提示词工作室');
        activate(scope.querySelector('#llm_prompt_studio_main_tabs'), 'llm_prompt_studio_library_tab', '缓存');
        window.requestAnimationFrame(() => {
            const header = scope.querySelector('#llm_prompt_studio_png_batch_tab .label-wrap');
            if (header?.getAttribute('aria-expanded') === 'false') header.click();
            scope.querySelector('#llm_prompt_studio_png_batch_tab')?.scrollIntoView({ behavior: 'auto', block: 'start' });
        });
    }

    function loadCollectorCache() {
        const target = componentInput("llm_prompt_studio_png_batch_payload");
        if (!target) {
            return status("error", "无法导入 Prompt", "未找到工作室导入入口");
        }
        const batch = componentValue("ppc_prompt_batch_cache");
        const records = Array.isArray(batch?.records) ? batch.records : [];
        if (!records.length) {
            return status("warning", "PNG Collector 暂无缓存", "请在 PNG Prompt Collector 读取 PNG 或载入 JSON 批次");
        }
        setValue(target, JSON.stringify(batch));
        openWorkspace();
        return status("warning", `正在导入 ${records.length} 条 Prompt`, "");
    }

    const receiveCollectorBatch = loadCollectorCache;

    window.llmPromptStudioPngBatch = {
        loadCollectorCache,
        receiveCollectorBatch,
        openWorkspace,
    };
})();
