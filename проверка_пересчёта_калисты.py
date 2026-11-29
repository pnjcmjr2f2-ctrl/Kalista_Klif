from copy import deepcopy
from unittest import TestCase, main
from unittest.mock import patch

from kalista_area import cast_area_spell
from kalista_characters import extract_kalista, restore_kalista
from kalista_engine import (
    DEFAULT, ELEMENTS, cast_spell, imported_friend, migrate, recalc, recalc_kalista,
    spell_damage_preview, start_combat, xp_needed,
)
from kalista_skills import spell_damage


def fixture():
    source = deepcopy(DEFAULT)
    source["ally"] = imported_friend()
    return migrate(source)


class KalistaRecalculationTests(TestCase):
    def test_personal_recalculation_matches_extracted_record(self):
        state = fixture()
        state["equipment"] = {"Проверочный предмет": {
            "name": "Посох", "int": 10, "wis": 4, "spi": 7, "spell_power": 3,
            "armor": 22, "attack": 12, "fire": 20,
        }}
        state.update(armor_adjustment=7, attack_adjustment=2, stat_adjustments={},
                     resist_adjustments={"Огонь": 3}, hp_current=9999, mana_current=9999)
        state["equipment_reserve"] = [{"name": "Посох в резерве", "rarity": "Легендарный", "int": 50}]
        start_combat(state)
        state["xp"] = xp_needed(state["level"]) + 19
        points = state["free_points"]
        record, remainder = extract_kalista(state)
        detached = record["fields"]
        spells, passives = deepcopy(detached["spells"]), deepcopy(detached["passives"])
        recalc_kalista(state)
        recalc_kalista(detached)

        after, remainder_after = extract_kalista(state)
        self.assertEqual(after, record)
        self.assertEqual(remainder_after, remainder)
        self.assertEqual(restore_kalista(record, remainder), state)
        expected = {
            "armor": 29, "phys_attack": 19, "hp_current": 840, "hp_max": 840,
            "mana_current": 700, "mana_max": 700, "spell_power": .17, "initiative": 10,
            "mana_regen": 21, "level": 22, "xp": 19, "free_points": points + 4,
            "control_resist": .035, "evasion_chance": .07,
        }
        self.assertEqual({key: detached[key] for key in expected}, expected)
        self.assertEqual(detached["resists"]["Огонь"], 28)
        self.assertAlmostEqual(detached["ritual_bonus"], .028)
        self.assertAlmostEqual(detached["fear_power"], 10 / 3 / 100)
        self.assertEqual(detached["equipment_reserve"][0]["growth"]["anchor_level"], 22)
        self.assertEqual(detached["spells"], spells)
        self.assertEqual(detached["passives"], passives)

    def test_public_recalc_initializes_skill_ranks_after_level_up(self):
        state = fixture()
        state["level"] = 23
        state["xp"] = xp_needed(23)
        spell = state["spells"][0]
        state["skill_ranks"] = {f"spell:{spell['id']}": 2}
        state["ally"]["skill_points"] = 0
        recalc(state)
        self.assertEqual(state["level"], 24)
        self.assertEqual(state["skill_points"], 5)
        self.assertEqual(spell["skill_rank"], 2)
        self.assertEqual(state["ally"]["skill_points"], state["ally"]["sheet_profile"]["level"] // 4)

    def test_single_and_area_damage_use_recalculated_stats(self):
        state = fixture()
        state["distance_mode"] = "meters"
        state["enemies"] = [
            dict(id=i, name=f"Цель {i}", level=21, hp=5000, hp_max=5000, armor=0,
                 resists=dict.fromkeys(ELEMENTS, 0), effects=[], initiative=1,
                 attack_damage=10, attack_type="Физический")
            for i in (1, 2)
        ]
        state = migrate(state)
        state["positions"].update(player=[0, 0], ally=[0, 6], **{"enemy:1": [4, 0], "enemy:2": [5, 0]})
        recalc(state)
        state["mana_current"] = state["mana_max"]
        spell = state["spells"][0]
        spell.update(reach="Любая", area_shape="circle", area_radius_m=0)
        mana = state["mana_current"]
        loss = spell_damage_preview(state, spell, state["enemies"][0], spell_damage(state, spell))["hp_loss"]
        self.assertGreater(loss, 0)
        with patch("kalista_engine.random.random", return_value=.99):
            cast_spell(state, spell, "enemy:1")
        self.assertEqual([actor["hp"] for actor in state["enemies"]], [5000 - loss, 5000])
        self.assertEqual(state["mana_current"], mana - spell["mana"])

        area = next(item for item in state["spells"] if item["name"] == "Адское дыхание")
        area.update(area_shape="cone", cone_length_m=8.0, cone_angle_deg=60.0, reach="Любая")
        mana = state["mana_current"]
        before = [actor["hp"] for actor in state["enemies"]]
        losses = [spell_damage_preview(state, area, actor, spell_damage(state, area))["hp_loss"]
                  for actor in state["enemies"]]
        self.assertTrue(all(losses))
        with patch("kalista_engine.random.random", return_value=.99):
            cast_area_spell(state, area, [1, 0])
        self.assertEqual([actor["hp"] for actor in state["enemies"]],
                         [hp - loss for hp, loss in zip(before, losses, strict=True)])
        self.assertEqual(state["mana_current"], mana - area["mana"])


if __name__ == "__main__":
    main()
