from copy import deepcopy
from unittest import TestCase, main

import kalista_engine as engine
from kalista_character_fields import KALISTA_ROOT_FIELDS
from проверка_боевых_циклов_калисты import fixture
from проверка_ходов_калисты import placement


class KalistaBattleOperationTests(TestCase):
    def assert_clean_root(self, state, detached):
        if detached:
            self.assertFalse(state.keys() & KALISTA_ROOT_FIELDS["character"])

    def test_activations_match_in_both_placements(self):
        source = fixture()
        engine.start_combat(source)
        source["passives"]["cold_calculation"]["used"] = False
        source["crit_boost_active"] = False
        source["ten"] = 5
        results = []
        for detached in (False, True):
            with self.subTest(detached=detached), placement(deepcopy(source), detached) as state:
                caster = engine.participant(state, "player")
                self.assertEqual(engine.special_availability(state, "cold_calculation"), (True, ""))
                messages = [engine.activate_special(state, "cold_calculation"),
                            engine.activate_special(state, "ritual_black_flame"),
                            engine.activate_shadow_invisibility(state)]
                self.assertEqual((caster["ten"], caster["ten_invis_turn_starts_left"]), (0, 2))
                self.assertTrue(caster["ten_invis"])
                self.assertTrue(caster["crit_boost_active"])
                self.assertTrue(caster["soul_flame_boost"])
                before = deepcopy(state)
                with self.assertRaisesRegex(ValueError, "Для сопротивлений нужно"):
                    engine.activate_shadow_resistance(state)
                with self.assertRaisesRegex(ValueError, "Уже использовано"):
                    engine.activate_special(state, "cold_calculation")
                self.assertEqual(state, before)
                caster["ten"] = 5
                messages.append(engine.activate_shadow_resistance(state))
                self.assertEqual((caster["ten"], caster["ten_resist_boost"]), (0, 2))
                self.assertTrue(all(not entry["counts"] for entry in state["turn_actions"]))
                self.assert_clean_root(state, detached)
                results.append((messages, deepcopy(state["turn_actions"])))
        self.assertEqual(results[:1], results[1:])

    def test_preview_matches_damage_without_mutating_either_placement(self):
        source = fixture()
        source["distance_mode"] = "meters"
        source["positions"].update(player=[0, 0], ally=[0, 7], **{"enemy:1": [1, 0]})
        action = engine.action_template("Проверочная атака", amount=400, damage_type="Огонь",
                                        reach="Дальняя")
        source["enemies"][0]["actions"] = [action]
        engine.start_combat(source)
        results = []
        for detached in (False, True):
            with self.subTest(detached=detached), placement(deepcopy(source), detached) as state:
                caster = engine.participant(state, "player")
                positions = state["positions"]
                point = positions["player"]
                before = deepcopy(state)
                visible = engine.preview_action(state, "enemy:1", action, "player")
                self.assertEqual(state, before)
                self.assertIs(positions["player"], point)
                self.assertIs(type(point[0]), int)
                expected = engine.damage_preview(caster, engine.action_amount(
                    engine.participant(state, "enemy:1"), action,
                ), "Огонь")["hp_loss"]
                self.assertGreater(expected, 0)
                self.assertEqual(visible["hp_max"], expected)
                self.assertEqual(visible["miss"], .5)
                candidate = deepcopy(state)
                engine.perform_action(candidate, "enemy:1", action["id"], ["player"], simulation=True)
                damaged = engine.participant(candidate, "player")["hp_current"]
                self.assertEqual(caster["hp_current"] - damaged, visible["hp_max"])
                caster["ten_invis"] = True
                before = deepcopy(state)
                hidden = engine.preview_action(state, "enemy:1", action, "player")
                self.assertEqual((hidden["incoming"], hidden["hp_max"]), (0, 0))
                self.assertEqual(state, before)
                self.assert_clean_root(state, detached)
                results.append((visible, hidden))
        self.assertEqual(results[:1], results[1:])

    def test_items_use_own_character_and_rejection_is_side_effect_free(self):
        source = fixture()
        engine.start_combat(source)
        source["inventory"] = [
            dict(name="Зелье HP", qty=3, use=dict(kind="heal", value=10000)),
            dict(name="Зелье MP", qty=1, use=dict(kind="mana", value=50)),
            dict(name="Щит", qty=1, use=dict(kind="shield", value=20, duration=2)),
            dict(name="Повреждённый предмет", qty=1, use=dict(kind="shield", value=-1)),
        ]
        results = []
        for detached in (False, True):
            with self.subTest(detached=detached), placement(deepcopy(source), detached) as state:
                caster = engine.participant(state, "player")
                heal, mana, shield, invalid = caster["inventory"]
                messages = [engine.use_item(state, item) for item in (heal, mana, shield)]
                self.assertEqual(caster["hp_current"], caster["hp_max"])
                self.assertEqual(caster["mana_current"], 150)
                self.assertEqual((heal["qty"], mana["qty"], shield["qty"]), (2, 0, 0))
                self.assertTrue(any(effect["source"] == "item:Щит" and effect["duration"] == 2
                                    for effect in caster["effects"]))
                before = deepcopy(state)
                self.assertIn("ресурс уже заполнен", engine.use_item(state, heal))
                with self.assertRaises(ValueError):
                    engine.use_item(state, invalid)
                with self.assertRaisesRegex(ValueError, "Предмет недоступен"):
                    engine.use_item(state, mana)
                self.assertEqual(state, before)
                self.assert_clean_root(state, detached)
                results.append((messages, deepcopy(state["turn_actions"])))
        self.assertEqual(results[:1], results[1:])


if __name__ == "__main__":
    main()
