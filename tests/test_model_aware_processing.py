"""Model-aware expansion and polishing through the normal processing entry point."""
import json
import unittest
from unittest.mock import patch

import test_prompt_review_fixes as review_helpers
import prompt_studio_core as core


LOADER = "<lora:FoxStyle:0.8>"
SOURCE = "A fox girl with blue eyes and one white tail. " + LOADER
MODEL_CASES = tuple(
    (next((model for model, value in core.MODEL_PRESET_FORMATS.items() if value == preset),
          "Auto / checkpoint default"), preset)
    for preset in core.PRESETS
)


def candidate_for(preset, expanded=False):
    if preset in {"Natural Language", "Flux Natural", "Krea 2 Natural"}:
        scene = (
            " She pours tea from a ceramic teapot at a garden table, viewed from above "
            "with her hands in the foreground and warm sunlight crossing the tabletop."
            if expanded else ""
        )
        return "A blue-eyed fox girl with one white tail." + scene + " " + LOADER
    details = ", pouring, teapot, garden, table, from_above, sunlight" if expanded else ""
    return "1girl, blue_eyes, fox_ears, white_tail" + details + ", " + LOADER


def user_payload(call):
    return json.loads(call[5].split("\n", 1)[1].rsplit("\n", 1)[0])


class ModelAwareProcessingTests(unittest.TestCase):
    def setUp(self):
        self.helpers = review_helpers.PromptReviewFixTests()
        self.overrides = patch.object(core, "_PROMPT_RULE_OVERRIDES", {})
        self.overrides.start()
        self.addCleanup(self.overrides.stop)

    def test_expansion_contract_develops_a_complete_scene_from_a_character(self):
        instruction = core.build_operation_instruction("Expand", "Krea 2").lower()
        for dimension in ("clothing", "scene", "action", "object", "composition", "viewpoint", "light"):
            with self.subTest(dimension=dimension):
                self.assertIn(dimension, instruction)
        self.assertIn("character", instruction)
        self.assertIn("preserv", instruction)
        self.assertIn("no extra user requirements", instruction)
        self.assertIn("narrower user-requested scope", instruction)
        self.assertIn("retain explicitly simple backgrounds or fixed poses", instruction)
        self.assertNotEqual(instruction, "expand only the aspects the user asks to develop.")

    def test_generation_contract_specifies_spatial_layout_and_checks_scene_coherence(self):
        api, calls = self.helpers.generation_api(candidate_for("Krea 2 Natural", expanded=True))
        result, system, status = self.helpers.invoke(
            api,
            "Generate",
            request="A fox girl at a tea table with a ceramic cup and a window behind her.",
            base_model="Krea 2",
            preset="Krea 2 Natural",
        )
        self.assertTrue(result, status)
        self.assertEqual(system, calls[0][4])
        system = system.lower()
        for rule in (
            "relative to the frame and each other",
            "key subjects, props and scene cues",
            "left/right",
            "held, resting, attached",
            "support and occlusion",
            "scale, perspective",
            "accidental overlap",
            "action/scene conflicts",
            "remove optional conflicts and preserve fixed facts",
        ):
            with self.subTest(rule=rule):
                self.assertIn(rule, system)

    def test_expansion_includes_scene_layout_and_conflict_review(self):
        system = core.build_system_prompt(
            "Krea 2 Natural", "Krea 2", "SFW", "", "", [], None, "", "",
            core.build_operation_instruction("Expand", "Krea 2"),
        ).lower()
        for rule in (
            "relative to the frame and each other",
            "left/right",
            "held, resting, attached",
            "support and occlusion",
            "scale, perspective",
            "accidental overlap",
            "action/scene conflicts",
            "setting",
            "remove optional conflicts and preserve fixed facts",
        ):
            with self.subTest(rule=rule):
                self.assertIn(rule, system)

    def test_polishing_contract_optimizes_model_vocabulary_and_attribute_binding(self):
        instruction = core.build_operation_instruction("Polish", "Krea 2").lower()
        for concept in ("model", "text-encoder", "tag", "natural", "attribute", "preserv"):
            with self.subTest(concept=concept):
                self.assertIn(concept, instruction)
        self.assertRegex(instruction, r"redundan|duplicat")
        self.assertRegex(instruction, r"order|prioriti")
        self.assertIn("without adding a new scene, action or prop", instruction)
        self.assertIn(
            "leave unprovided pose, expression, environment, objects, camera and lighting unspecified",
            instruction,
        )
        self.assertIn("every output fact is supported by the source or user requirements", instruction)
        self.assertNotEqual(instruction, "polish the supplied source while preserving its meaning.")

    def test_expansion_sends_clothing_design_and_preservation_rules(self):
        sources = (
            SOURCE,
            SOURCE + " She wears a pale cream blouse with a mint ribbon and a brown skirt.",
        )
        for model, preset in MODEL_CASES:
            for source in sources:
                with self.subTest(model=model, source=source):
                    api, calls = self.helpers.generation_api(candidate_for(preset, expanded=True))
                    result, status = self.helpers.invoke(
                        api, "Expand", source=source, base_model=model, preset=preset,
                    )
                    self.assertTrue(result, status)
                    system = calls[0][4]
                    for rule in (
                        "When clothing is unspecified, design one coherent outfit",
                        "suited to the character, setting and action",
                        "garment types, coordinated colors, cut or fit, fabric or texture",
                        "When clothing is supplied, preserve its types, colors, patterns, accessories and coverage",
                        "developing only unspecified details visible in frame",
                        "Keep clothing compatible with pose and anatomy",
                        "Respect explicit limits on clothing additions",
                    ):
                        self.assertIn(rule, system)
                    self.assertEqual(user_payload(calls[0])["request"], source)

    def test_expansion_sends_coherent_limb_and_action_rules_for_hand_interactions(self):
        source = (
            "A fox girl with aqua eyes and one white tail. "
            "A blue butterfly rests on her outstretched fingertip. " + LOADER
        )
        for model, preset in MODEL_CASES:
            with self.subTest(model=model, preset=preset):
                api, calls = self.helpers.generation_api(candidate_for(preset, expanded=True))
                result, status = self.helpers.invoke(
                    api, "Expand", source=source, base_model=model, preset=preset,
                )
                self.assertTrue(result, status)
                system = calls[0][4]
                for rule in (
                    "one physically coherent instant with one primary action per subject",
                    "Respect anatomy and supplied limb count",
                    "bind each active hand to its action and contact point",
                    "when both hands have different roles, explicitly distinguish them",
                    "Leave an uninvolved hand relaxed",
                    "Never assign simultaneous incompatible tasks to the same limb or imply extra limbs",
                    "Preserve explicit user actions and simplify optional invented gestures",
                    "Check limb assignments, contacts and simultaneous actions",
                ):
                    self.assertIn(rule, system)
                self.assertEqual(user_payload(calls[0])["request"], source)

    def test_expansion_adds_a_fresh_variation_direction_without_a_user_batch(self):
        api, calls = self.helpers.generation_api(candidate_for("Krea 2 Natural", expanded=True))
        api._expand_or_polish.__globals__["_independent_creative_directive"] = (
            lambda **_kwargs: "Optional underused variation lenses: viewpoint and setting."
        )
        result, status = self.helpers.invoke(
            api, "Expand", source=SOURCE, base_model="Krea 2", preset="Krea 2 Natural",
        )
        self.assertTrue(result, status)
        self.assertIn("Optional underused variation lenses: viewpoint and setting.", calls[0][4])

    def test_character_only_expansion_uses_each_selected_preset_without_extra_requirements(self):
        for model, preset in MODEL_CASES:
            with self.subTest(model=model, preset=preset):
                candidate = candidate_for(preset, expanded=True)
                api, calls = self.helpers.generation_api(candidate)
                result, status = self.helpers.invoke(
                    api, "Expand", source=SOURCE, base_model=model, preset=preset,
                )
                self.assertTrue(result, status)
                self.assertIn(LOADER, result)
                self.assertEqual(len(calls), 1)
                system = calls[0][4]
                self.assertIn(core.PRESETS[preset], system)
                self.assertIn(core.build_operation_instruction("Expand", model), system)
                self.assertNotIn("<faithful_edit_contract>", system)
                payload = user_payload(calls[0])
                self.assertEqual(payload["request"], SOURCE)
                self.assertEqual(payload["user_requirements"], "")

    def test_polishing_uses_each_model_profile_and_preserves_the_source(self):
        for model, preset in MODEL_CASES:
            with self.subTest(model=model, preset=preset):
                api, calls = self.helpers.generation_api(candidate_for(preset))
                result, status = self.helpers.invoke(
                    api, "Polish", source=SOURCE, base_model=model, preset=preset,
                )
                self.assertTrue(result, status)
                self.assertIn(LOADER, result)
                self.assertEqual(len(calls), 1)
                system = calls[0][4]
                self.assertIn(core.PRESETS[preset], system)
                self.assertIn(core.build_operation_instruction("Polish", model), system)
                self.assertIn("<faithful_edit_contract>", system)
                self.assertEqual(user_payload(calls[0])["request"], SOURCE)

    def test_expansion_keeps_explicit_scope_requirements_in_the_actual_request(self):
        requirements = "Keep the white background. Expand only the hand pose."
        api, calls = self.helpers.generation_api(
            "A blue-eyed fox girl with one white tail holds her hands together against a white background. "
            + LOADER
        )
        result, status = self.helpers.invoke(
            api, "Expand", source=SOURCE, base_model="Krea 2", user_instruction=requirements,
        )
        self.assertTrue(result, status)
        payload = user_payload(calls[0])
        self.assertEqual(payload["user_requirements"], requirements)
        self.assertIn("Keep the white background", " ".join(payload["deterministic_constraints"]))

    def test_chained_operations_send_the_converted_prompt_to_the_correct_second_stage(self):
        for action, follow_up in (("ConvertThenExpand", "Expand"), ("ConvertThenPolish", "Polish")):
            for model, preset in MODEL_CASES:
                with self.subTest(action=action, model=model, preset=preset):
                    converted = candidate_for(preset)
                    candidate = candidate_for(preset, expanded=follow_up == "Expand")
                    api, calls = self.helpers.generation_api([converted, candidate])
                    result, status = self.helpers.invoke(
                        api, action, source=SOURCE, base_model=model, preset=preset,
                        user_instruction="Preserve the blue eyes.",
                    )
                    self.assertTrue(result, status)
                    self.assertIn(LOADER, result)
                    self.assertEqual(len(calls), 2)
                    self.assertIn(core.build_operation_instruction("Convert", model), calls[0][4])
                    self.assertIn(core.build_operation_instruction(follow_up, model), calls[1][4])
                    for call in calls:
                        self.assertIn(core.PRESETS[preset], call[4])
                        self.assertEqual(user_payload(call)["user_requirements"], "Preserve the blue eyes.")
                    self.assertTrue(user_payload(calls[1])["request"].startswith(converted))

    def test_quality_retries_keep_the_model_and_operation_guidance(self):
        for operation in ("Expand", "Polish"):
            for model in ("Krea 2", "Flux", "NoobAI"):
                preset = core.MODEL_PRESET_FORMATS[model]
                with self.subTest(operation=operation, model=model):
                    candidate = candidate_for(preset, expanded=operation == "Expand")
                    api, calls = self.helpers.generation_api(["Let me explain.", candidate])
                    result, status = self.helpers.invoke(
                        api, operation, source=SOURCE, base_model=model,
                    )
                    self.assertTrue(result, status)
                    self.assertEqual(len(calls), 2)
                    self.assertIn("QUALITY RETRY", calls[1][4])
                    for call in calls:
                        self.assertIn(core.PRESETS[preset], call[4])
                        self.assertIn(core.build_operation_instruction(operation, model), call[4])
                        self.assertEqual(user_payload(call)["request"], SOURCE)

    def test_saved_custom_operation_rules_still_take_effect(self):
        for operation in ("Expand", "Polish"):
            with self.subTest(operation=operation):
                custom = "Custom operation rule for " + operation
                core.set_prompt_rule_overrides({"operation." + operation: custom})
                api, calls = self.helpers.generation_api(candidate_for("Krea 2 Natural"))
                result, status = self.helpers.invoke(
                    api, operation, source=SOURCE, base_model="Krea 2",
                )
                self.assertTrue(result, status)
                self.assertIn("<operation_template>\n" + custom + "\n</operation_template>", calls[0][4])

    def test_weighted_tokens_survive_both_processing_operations(self):
        weighted = "(blue_eyes:1.25)"
        source = "1girl, " + weighted + ", fox_ears, " + LOADER
        for operation in ("Expand", "Polish"):
            with self.subTest(operation=operation):
                candidate = source + (", pouring, teapot, garden" if operation == "Expand" else "")
                api, calls = self.helpers.generation_api(candidate)
                result, status = self.helpers.invoke(
                    api, operation, source=source, preset="NoobAI Tags", base_model="NoobAI",
                )
                self.assertTrue(result, status)
                self.assertIn(weighted, result)
                self.assertIn(LOADER, result)
                self.assertEqual(user_payload(calls[0])["request"], source)

    def test_saved_previous_default_operation_rules_are_removed_from_supplements(self):
        old_rules = {
            "Expand": "Expand only the aspects the user asks to develop.",
            "Polish": "Polish the supplied source while preserving its meaning.",
        }
        for operation, old_rule in old_rules.items():
            with self.subTest(operation=operation):
                system = core.build_system_prompt(
                    "Krea 2 Natural", "Krea 2", "SFW", "", "", [],
                    system_override=old_rule + "\nKeep the clover hair ornament.",
                    operation=operation,
                    operation_instruction=core.build_operation_instruction(operation, "Krea 2"),
                )
                marker = '<system_supplement purpose="compatible-content-notes" encoding="json">\n'
                supplement = json.loads(system.split(marker, 1)[1].split("\n</system_supplement>", 1)[0])
                self.assertEqual(supplement["notes"], "Keep the clover hair ornament.")


if __name__ == "__main__":
    unittest.main()
