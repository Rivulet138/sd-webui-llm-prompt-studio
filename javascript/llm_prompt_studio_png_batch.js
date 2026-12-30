(function () {
    "use strict";

    let pendingBatch = "";

    function root() {
        return typeof gradioApp === "function" ? gradioApp() : document;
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

    function waitForMount(selector, container = root()) {
        const existing = container.querySelector(selector);
        if (existing) return existing;
        return new Promise(resolve => {
            const finish = element => {
                observer.disconnect();
                window.clearTimeout(timeout);
                resolve(element);
            };
            const observer = new MutationObserver(() => {
                const element = container.querySelector(selector);
                if (element) finish(element);
            });
            const timeout = window.setTimeout(() => finish(null), 3000);
            observer.observe(container, { childList: true, subtree: true });
        });
    }

    function afterRender() {
        return new Promise(resolve => window.requestAnimationFrame(() => window.requestAnimationFrame(resolve)));
    }

    async function openWorkspace() {
        const scope = root();
        function activate(container, panelId, label) {
            const buttons = Array.from(container?.querySelectorAll('button[role="tab"]') || []);
            const button = buttons.find(item => (item.getAttribute('aria-controls') || '').split(/\s+/).includes(panelId))
                || buttons.find(item => item.textContent.trim() === label);
            if (button && button.getAttribute("aria-selected") !== "true") button.click();
        }
        activate(scope.querySelector('#tabs'), 'tab_llm_prompt_studio', 'LLM 提示词工作室');
        const tabs = await waitForMount('#llm_prompt_studio_main_tabs');
        if (!tabs) return null;
        activate(tabs, 'llm_prompt_studio_library_tab', '缓存');
        const panel = await waitForMount('#llm_prompt_studio_png_batch_tab');
        if (!panel) return null;
        const header = await waitForMount(":scope > button.label-wrap", panel);
        if (!header) return null;
        // The accordion content is lazy-mounted on the first expansion.
        await afterRender();
        const content = panel.querySelector(':scope > [data-testid="accordion-content"]');
        if (!content || window.getComputedStyle(content).display === "none") {
            header.click();
        }
        const control = await waitForMount("#llm_prompt_studio_png_collector_pull", panel);
        await afterRender();
        if (!control?.getClientRects().length) return null;
        panel.scrollIntoView({ behavior: "auto", block: "start" });
        return panel;
    }

    function loadCollectorCache() {
        if (pendingBatch) {
            const payload = pendingBatch;
            pendingBatch = "";
            return payload;
        }
        const batch = componentValue("ppc_prompt_batch_cache");
        return Array.isArray(batch?.records) && batch.records.length ? JSON.stringify(batch) : "";
    }

    async function receiveCollectorBatch(batch) {
        const panel = await openWorkspace();
        if (!panel) return false;
        const button = panel.querySelector("button#llm_prompt_studio_png_collector_pull");
        if (!button || button.disabled) return false;
        pendingBatch = JSON.stringify(batch);
        button.click();
        return true;
    }

    window.llmPromptStudioPngBatch = {
        loadCollectorCache,
        receiveCollectorBatch,
        openWorkspace,
    };
})();
