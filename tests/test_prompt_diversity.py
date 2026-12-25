"""Diversity layer: content-only duplicate rule, lexicon recipe, persistent memory.

These tests extract the real functions from ``prompt_studio_ui.py`` (the module
itself requires Forge + Gradio), so the rules under test are the shipped ones.
"""
import collections
import itertools
import random
import tempfile
import threading
import unittest
import uuid
from collections.abc import Iterable
from pathlib import Path

from types import SimpleNamespace

from test_queue_regressions import StudioDB, ui_functions
from prompt_studio_core import (
    LLMRequestError,
    build_operation_instruction,
    build_system_prompt,
    build_user_message,
)
from prompt_studio_lexicon_sampling import sample_references, sample_terms
from prompt_studio_generation import run_llm_generation

DIVERSITY_CONSTANTS = (
    "_DIVERSITY_SETTINGS_KEY", "_DIVERSITY_SETTINGS_DEFAULTS",
    "_MIN_INDEPENDENT_BATCH_TEMPERATURE", "_MAX_RESPONSE_RETRIES",
    "_RECIPE_DIMENSION_RULES", "_RECIPE_EXCLUDED_CATEGORY_HINTS",
    "_RECIPE_LABELS", "_RECIPE_USED_TERMS", "_RECIPE_USED_TERMS_LOCK",
    "_RECIPE_USED_TERMS_LIMIT", "_STATIC_REFERENCE_BLOCKLIST",
    "_KEMONOMIMI_MARKERS", "_KEMONOMIMI_REFERENCE_CATEGORY_HINTS",
    "_KEMONOMIMI_REFERENCE_EXCLUDED_HINTS", "_SOURCE_DUPLICATION_WINDOW",
)

DIVERSITY_FUNCTIONS = (
    "_is_kemonimimi_request", "_kemonimimi_reference_categories",
    "_coerce_bool", "_diversity_int", "_diversity_settings",
    "_sample_lexicon_terms", "_lexicon_recipe", "_weighted_category",
    "_recipe_schedule", "_source_duplication", "_recipe_directive_block",
    "_static_prompt_reference",
)

FIXED_SOURCE = "FIXED PROMPT: young girl"

KITCHEN_A = (
    "A young girl with soft animal ears and a fluffy tail stands in a sunlit wooden kitchen, "
    "wearing a cream sweater, holding a wooden spoon over a mixing bowl."
)
KITCHEN_B = (
    "A single girl with fluffy ears and a soft tail is standing inside a bright wooden kitchen "
    "in the morning, dressed in a cream sweater, with a wooden spoon in hand."
)
STREET_C = (
    "A girl with animal ears and a fluffy tail crouches on a rain-soaked stone street at midnight, "
    "wearing a yellow raincoat, holding a paper lantern above her head."
)


class DiversityLayerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.db = StudioDB(self.root / "diversity.db")
        self.api = self.api_for(self.db)

    @staticmethod
    def api_for(db):
        return ui_functions(
            *DIVERSITY_FUNCTIONS,
            constants=DIVERSITY_CONSTANTS,
            DB=db,
            Counter=collections.Counter,
            Iterable=Iterable,
            random=random,
            itertools=itertools,
            uuid=uuid,
            threading=threading,
            _sample_lexicon_references=sample_references,
            _sample_lexicon_terms_impl=sample_terms,
            _run_llm_generation_impl=run_llm_generation,
        )

    def make_lexicon(self):
        files = {
            "动作/基础动作/姿势.txt": ["crouching", "leaning forward", "kneeling"],
            "场景/室内场景/房间.txt": ["attic studio", "greenhouse", "library corner"],
            "物品/日用杂货/器具.txt": ["brass kettle", "paper lantern", "straw broom"],
            "表情/情绪.txt": ["gentle smile", "surprised blink"],
            "颜色/冷色.txt": ["teal", "amber", "crimson"],
            "人物/角色身份.txt": ["named original character"],
            "人物/人数.txt": ["1girl", "2girls", "3girls"],
            "服饰/上衣.txt": ["wool cardigan"],
        }
        for relative, terms in files.items():
            path = self.root / "lexicon" / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("\n".join(terms) + "\n", encoding="utf-8")
        self.db.index_wildcards(self.root / "lexicon")

    def enable_recipe(self):
        self.db.set_setting(self.api._DIVERSITY_SETTINGS_KEY, {"recipe_enabled": True})

    # Duplicate filtering is intentionally absent. Every request reaches the LLM.
    def test_sources_are_kept_without_duplicate_metadata(self):
        same = "固定主体：young girl。创作一条完整的单图 Prompt"
        sources = [same, same, same, "a cat sleeping on a warm roof at noon"]
        kept, stats = self.api._source_duplication(list(sources))
        self.assertEqual(kept, sources)
        self.assertEqual(stats, {})

    # -- lexicon recipe -------------------------------------------------
    def test_recipe_uses_visual_dimensions_only_and_never_repeats(self):
        self.make_lexicon()
        self.enable_recipe()
        used = set()
        first = self.api._lexicon_recipe(used, 3)
        second = self.api._lexicon_recipe(used, 3)
        self.assertTrue(first)
        self.assertTrue(second)
        self.assertLessEqual(len(first), 3)
        self.assertEqual(len({dimension for dimension, _name, _term in first}), len(first))
        self.assertFalse({term for _d, _n, term in first} & {term for _d, _n, term in second})
        catalog = self.db.wildcard_terms_by_category()
        for _dimension, category, term in [*first, *second]:
            self.assertIn(term, catalog[category])
            self.assertNotIn("人物", category)
            self.assertNotIn("服饰", category)

    def test_recipe_can_be_disabled_and_bounded(self):
        self.make_lexicon()
        self.enable_recipe()
        self.db.set_setting(self.api._DIVERSITY_SETTINGS_KEY, {"recipe_enabled": False})
        self.assertEqual(self.api._lexicon_recipe(set(), 3), [])
        self.enable_recipe()
        self.db.set_setting(self.api._DIVERSITY_SETTINGS_KEY, {"recipe_dimensions": 2})
        picks = self.api._lexicon_recipe(set())
        self.assertLessEqual(len(picks), 2)

    def test_recipe_is_disabled_by_default(self):
        self.make_lexicon()
        self.assertFalse(self.api._diversity_settings()["recipe_enabled"])
        self.assertEqual(self.api._lexicon_recipe(set()), [])

    def test_recipe_block_states_fixed_content_wins(self):
        block = self.api._recipe_directive_block([("action", "动作/基础动作", "crouching")])
        self.assertIn("OPTIONAL LOCAL RECIPE", block)
        self.assertIn("action or pose: crouching", block)
        self.assertIn("drop that item", block)
        self.assertEqual(self.api._recipe_directive_block([]), "")

    def test_recipe_schedule_is_balanced_and_deterministic(self):
        first = [self.api._recipe_schedule(index, 12345) for index in range(1, 8)]
        again = [self.api._recipe_schedule(index, 12345) for index in range(1, 8)]
        self.assertEqual(first, again)
        self.assertTrue(all(len(item) == 3 for item in first))
        # Seven consecutive items must not repeat a dimension mix.
        self.assertEqual(len({tuple(sorted(item)) for item in first}), 7)
        other = [self.api._recipe_schedule(index, 999) for index in range(1, 8)]
        self.assertNotEqual(first, other)

    def test_recipe_honours_the_planned_dimensions(self):
        self.make_lexicon()
        self.enable_recipe()
        picks = self.api._lexicon_recipe(set(), dimensions=("action", "setting"))
        self.assertEqual([dimension for dimension, _name, _term in picks], ["action", "setting"])

    def test_count_tags_never_enter_the_optional_vocabulary(self):
        self.make_lexicon()
        reference = self.api._static_prompt_reference("young girl")
        blocked = {"1girl", "2girls", "3girls"}
        self.assertFalse({term.casefold() for term in reference} & blocked, reference)
        # The lexicon still contributes non-identity vocabulary.
        self.assertTrue(reference)

    # -- settings -------------------------------------------------------
    def test_settings_are_clamped_and_tolerate_bad_values(self):
        self.db.set_setting(self.api._DIVERSITY_SETTINGS_KEY, {
            "retry_limit": "many", "similarity_threshold": 9, "recipe_dimensions": 99,
            "recipe_enabled": "no", "memory_per_source": -4,
        })
        settings = self.api._diversity_settings()
        self.assertLessEqual(settings["recipe_dimensions"], 6)
        self.assertFalse(settings["recipe_enabled"])
        self.assertFalse(settings["batch_temperature_floor"])


GENERATE_FUNCTIONS = DIVERSITY_FUNCTIONS + ("_run_llm_generation", "_generate",)
CONNECTION = {
    "retry_count": 0, "thinking_enabled": False, "thinking_budget": 0,
    "reasoning_effort": "", "top_p": None, "top_k": None,
}


class GenerateGateTests(unittest.TestCase):
    """Batch generation makes no post-generation similarity decision."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db = StudioDB(Path(self.tmp.name) / "gate.db")
        self.calls = []

    def build(self, responses):
        pending = list(responses)

        def fake_call(*args, **kwargs):
            self.calls.append(SimpleNamespace(system=args[4], temperature=args[6], kwargs=kwargs))
            if isinstance(pending[0], Exception):
                raise pending.pop(0)
            return pending.pop(0)

        return ui_functions(
            *GENERATE_FUNCTIONS,
            constants=DIVERSITY_CONSTANTS,
            DB=self.db,
            Counter=collections.Counter,
            Iterable=Iterable,
            random=random,
            itertools=itertools,
            uuid=uuid,
            threading=threading,
            _sample_lexicon_references=sample_references,
            _sample_lexicon_terms_impl=sample_terms,
            _run_llm_generation_impl=run_llm_generation,
            call_llm=fake_call,
            CREDENTIALS=SimpleNamespace(resolve=lambda *args: "fake-key"),
            build_system_prompt=build_system_prompt,
            build_user_message=build_user_message,
            build_operation_instruction=build_operation_instruction,
            _canonical_provider=lambda value: value or "OpenAI Compatible",
            _resolve_preset_model=lambda preset, model: (preset, model),
            _canonical_output_mode=lambda value: value or "Plain Prompt",
            _aligned_preset=lambda preset, model: (preset, False),
            _fallback_request_kwargs=lambda connection: {},
            _finalize_generated_prompt=lambda result, *args, **kwargs: result,
            _safe_error=str,
            LLMRequestError=LLMRequestError,
        )

    def generate(self, api, directive="Independent batch item.", history=None, preserve=True):
        return api._generate(
            request="", source_tags="young girl", preset="Krea 2 Natural", system_override="",
            base_model="Krea 2", safety="SFW", nsfw_injection="", user_instruction="",
            provider="OpenAI Compatible", endpoint="http://127.0.0.1:1234/v1", model="fake-model",
            api_key="fake-key", temperature=1.1, timeout=30, max_tokens=1024, send_temperature=True,
            remove_bad=True, remove_terms="", shuffle=False, spaces=False, max_tags=0,
            structured_mode="Plain Prompt", region_count=1, save_score=0, cache_result=False,
            batch_directive=directive, batch_history=history or [],
            connection_settings=CONNECTION, preserve_inference_settings=preserve,
        )

    def test_single_generation_is_untouched_by_the_gate(self):
        api = self.build([STREET_C])
        prompt, _system, status = self.generate(api, directive="")
        self.assertEqual(prompt, STREET_C)
        self.assertEqual(len(self.calls), 1)
        self.assertNotIn("DIVERSITY RETRY", self.calls[0].system)
        self.assertEqual(status, "生成完成")

    def test_batch_generation_does_not_retry_for_similarity_or_store_history(self):
        api = self.build([KITCHEN_B, STREET_C])
        prompt, _system, status = self.generate(api, history=[KITCHEN_A])
        self.assertEqual(prompt, KITCHEN_B)
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(status, "生成完成")
        self.assertEqual(self.db.get_setting("prompt_diversity_memory_v1", {}), {})

    def test_temperature_floor_respects_preservation_setting(self):
        api = self.build([STREET_C])
        self.generate(api, history=[KITCHEN_A], preserve=True)
        self.assertAlmostEqual(self.calls[0].temperature, 1.1)
        self.db.set_setting(api._DIVERSITY_SETTINGS_KEY, {"batch_temperature_floor": True})
        self.calls.clear()
        api = self.build([STREET_C])
        self.generate(api, history=[KITCHEN_A], preserve=True)
        self.assertAlmostEqual(self.calls[0].temperature, api._MIN_INDEPENDENT_BATCH_TEMPERATURE)
        self.calls.clear()
        api = self.build([STREET_C])
        self.generate(api, history=[KITCHEN_A], preserve=False)
        self.assertAlmostEqual(self.calls[0].temperature, api._MIN_INDEPENDENT_BATCH_TEMPERATURE)


if __name__ == "__main__":
    unittest.main()
