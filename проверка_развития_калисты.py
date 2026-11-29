from copy import deepcopy
from unittest import TestCase, main

import kalista_engine as engine
import kalista_skills as skills
from kalista_character_fields import KALISTA_ROOT_FIELDS
from kalista_loot import assign_loot, equip_root_reserve
from проверка_боевых_циклов_калисты import fixture
from проверка_ходов_калисты import placement


class KalistaDevelopmentTests(TestCase):
    def compare_placements(self, source, operation):
        results = []
        for detached in (False, True):
            with self.subTest(detached=detached), placement(deepcopy(source), detached) as state:
                outcome = operation(state)
                caster = engine.participant(state, "player")
                fields = KALISTA_ROOT_FIELDS["character"]
                results.append(({key: value for key, value in caster.items() if key in fields}, outcome))
                if detached:
                    self.assertFalse(state.keys() & fields)
        self.assertEqual(results[:1], results[1:])

    def test_public_recalc_updates_character_and_party_skills(self):
        source = fixture()
        source.update(hp_current=90000, mana_current=90000, xp=engine.xp_needed(source["level"]) + 7)
        points = source["free_points"]
        expected_level = source["level"] + 1

        def verify(state):
            engine.recalc(state)
            caster = engine.participant(state, "player")
            self.assertEqual((caster["level"], caster["xp"], caster["free_points"]),
                             (expected_level, 7, points + 4))
            self.assertEqual(caster["hp_current"], caster["hp_max"])
            self.assertEqual(caster["mana_current"], caster["mana_max"])
            self.assertEqual(caster["skill_points"], expected_level // 4)
            self.assertEqual(state["positions"], source["positions"])

        self.compare_placements(source, verify)

    def test_skill_purchase_and_rejected_operations(self):
        source = fixture()

        def verify(state):
            caster = engine.participant(state, "player")
            budget = caster["skill_points"]
            spell_key = f"spell:{caster['spells'][0]['id']}"
            passive_key = "passive:cold_calculation"
            skills.upgrade(state, "player", spell_key)
            skills.upgrade(state, "player", passive_key)
            engine.recalc(state)
            caster = engine.participant(state, "player")
            self.assertEqual(caster["skill_points"], budget - 2)
            self.assertEqual(dict(skills.entries(state, "player"))[spell_key]["skill_rank"], 2)
            self.assertEqual(caster["passives"]["cold_calculation"]["skill_rank"], 2)
            self.assertEqual(caster["hp_current"], source["hp_current"])

            caster["skill_points"] = 99  # A failed validation must not publish even a normalization.
            before = deepcopy(state)
            with self.assertRaisesRegex(ValueError, "не существует"):
                skills.upgrade(state, "player", "spell:missing")
            self.assertEqual(state, before)

            state["combat_active"] = True
            before = deepcopy(state)
            with self.assertRaisesRegex(ValueError, "вне боя"):
                skills.upgrade(state, "player", spell_key)
            self.assertEqual(state, before)
            state["combat_active"] = False

        self.compare_placements(source, verify)

    def test_award_and_equip_once_without_reapplying_battle_rewards(self):
        source = fixture()
        gear = dict(name="Наградной посох", type="Оружие", qty=1, desc="",
                    rarity="Легендарный", use=None,
                    gear=dict(slot="Оружие 1", root_bonuses={"attack": 20, "int": 30},
                              ally_bonuses={"Атака": 20}))
        potion = dict(name="Наградное зелье", type="Расходник", qty=2, desc="",
                      rarity="Обычный", use={"kind": "heal", "value": 10})
        source["loot_batches"] = [dict(battle_id="test", items=[
            dict(id=key, item=item, recipient="", discarded=False)
            for key, item in (("gear", gear), ("potion", potion))
        ])]

        def verify(state):
            xp = source["xp"]
            assign_loot(state, "potion", "player")
            assign_loot(state, "gear", "player")
            caster = engine.participant(state, "player")
            self.assertEqual(caster["inventory"][-1], potion)
            self.assertEqual(caster["equipment_reserve"][-1]["growth"]["owner"], "player")
            equip_root_reserve(state, "gear:0")
            caster = engine.participant(state, "player")
            self.assertEqual(caster["equipment"]["Оружие 1 (посох)"]["name"], gear["name"])
            self.assertEqual(caster["xp"], xp)
            self.assertEqual(caster["hp_current"], source["hp_current"])
            self.assertEqual(caster["mana_current"], source["mana_current"])
            self.assertEqual(state["ally"], source["ally"])
            before = deepcopy(state)
            with self.assertRaisesRegex(ValueError, "уже выдана"):
                assign_loot(state, "potion", "player")
            with self.assertRaisesRegex(ValueError, "надет или отсутствует"):
                equip_root_reserve(state, "gear:0")
            self.assertEqual(state, before)
            return state["loot_batches"]

        self.compare_placements(source, verify)


if __name__ == "__main__":
    main()
