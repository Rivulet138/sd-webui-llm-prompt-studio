const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");

const css = fs.readFileSync(path.join(__dirname, "..", "style.css"), "utf8");

// Inspect the cascade of repeated, exact selectors used by these regressions.
// This deliberately does not model inheritance, specificity, or media queries.
function declarations(selector) {
    const result = {};
    const source = css.replace(/\/\*[\s\S]*?\*\//g, "");
    for (const rule of source.matchAll(/([^{}]+)\{([^{}]*)\}/g)) {
        if (rule[1].trim() !== selector) continue;
        for (const declaration of rule[2].split(";")) {
            const colon = declaration.indexOf(":");
            if (colon < 0) continue;
            result[declaration.slice(0, colon).trim()] = declaration.slice(colon + 1).trim();
        }
    }
    return result;
}

test("main workbench, tabs, and template controls retain their final layout", () => {
    const tabs = "#llm_prompt_studio_main_tabs";
    assert.equal(declarations(tabs)["max-width"], "none");
    assert.equal(declarations(tabs).margin, "0 auto");
    assert.equal(declarations(`${tabs} .gradio-tabitem`).padding, ".75rem .3rem");
    assert.equal(declarations(`${tabs} .lps-main-workbench`)["align-items"], "stretch");
    assert.equal(declarations(`${tabs} .lps-main-workbench`).gap, ".9rem");
    assert.equal(declarations(`${tabs} > .tab-nav`).gap, ".35rem");
    assert.equal(declarations(`${tabs} > .tab-nav`)["border-bottom"], "1px solid var(--lps-border)");
    assert.equal(declarations(`${tabs} > .tab-nav button`)["min-height"], "2.35rem");
    assert.equal(declarations(`${tabs} > .tab-nav button`)["font-weight"], "650");
    assert.equal(declarations(`${tabs} .lps-template-picker > :first-child`).flex, "1 1 18rem");
    const button = declarations(`${tabs} .lps-template-picker > button`);
    assert.equal(button.flex, "0 0 auto");
    assert.equal(button["min-width"], "7rem");
});

test("status styling preserves standalone inline feedback and main-panel borders", () => {
    const inline = declarations(".lps-status");
    assert.equal(inline.display, "block");
    assert.equal(inline["min-height"], "1.8rem");
    assert.equal(inline.border, "1px solid var(--border-color-primary, #555)");
    assert.equal(inline["overflow-wrap"], "anywhere");
    const main = declarations("#llm_prompt_studio_main_tabs .lps-status");
    assert.equal(main["min-height"], "2rem");
    assert.equal(main.padding, ".55rem .7rem");
    assert.equal(main.border, "1px solid var(--lps-border)");
    assert.equal(main.background, "var(--lps-surface-soft)");
    assert.equal(declarations("#llm_prompt_studio_main_tabs .lps-status:empty").display, "none");
});

test("panels and dropdowns preserve restored borders and theme backgrounds", () => {
    const tabs = "#llm_prompt_studio_main_tabs";
    for (const selector of [tabs, `${tabs} .lps-panel`]) {
        assert.equal(declarations(selector).border, "1px solid var(--lps-border)");
    }
    assert.equal(declarations(`${tabs} .gradio-dropdown`).background, "transparent");
    const wrap = declarations(`${tabs} .gradio-dropdown .wrap`);
    assert.equal(wrap.border, "1px solid var(--lps-border) !important");
    assert.equal(wrap.background, "var(--lps-surface-raised) !important");
    const input = declarations(`${tabs} .gradio-dropdown input`);
    assert.equal(input["border-color"], "transparent !important");
    assert.equal(input.background, "var(--lps-surface-raised) !important");
    assert.doesNotMatch(css, /background(?:-color)?\s*:\s*(?:black|#000(?:000)?)(?=\s*[;!}])/i);
});
