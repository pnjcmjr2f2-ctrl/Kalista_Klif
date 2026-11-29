from copy import deepcopy
from unittest import TestCase, main
from unittest.mock import patch

import kalista_engine as e
from kalista_area import cast_area_spell
from kalista_characters import extract_kalista, restore_kalista
from kalista_skills import spell_damage


def combat_fixture():
    state = deepcopy(e.DEFAULT)
    state["ally"] = e.imported_friend()
    state["distance_mode"] = "meters"
    state["enemies"] = [
        dict(id=i, name=f"Цель {i}", level=21, hp=5000, hp_max=5000, armor=0,
             resists=dict.fromkeys(e.ELEMENTS, 0), effects=[], initiative=1,
             attack_damage=10, attack_type="Физический")
        for i in (1, 2)
    ]
    state = e.migrate(state)
    e.recalc(state)
    state["positions"].update(player=[0, 0], ally=[0, 6], **{"enemy:1": [4, 0], "enemy:2": [5, 0]})
    state["mana_current"] = state["mana_max"]
    e.start_combat(state)
    return state


class SpellResourceTests(TestCase):
    def test_personal_spell_logic_accepts_only_extracted_character_fields(self):
        state = combat_fixture()
        state.update(last_school="Огонь", pepel=5, ten=4,
                     soul_flame_boost=True, mana_reserve_armed=False)
        record, remainder = extract_kalista(state)
        caster = record["fields"]
        spell = next(item for item in caster["spells"] if item["name"] == "Пламя души")
        spell.update(gives="both", cd_max=3)
        cost = spell["mana"]
        dual, soul = e.spell_bonuses(caster, spell)
        self.assertTrue(soul)
        dark = next(item for item in caster["spells"] if item["school"] == "Тьма" and e.spell_action(item) == "damage")
        self.assertEqual(e.spell_bonuses(caster, dark), (True, False))
        self.assertGreater(spell_damage(caster, spell, dual, soul), spell_damage(caster, spell))
        e.spend_spell_resources(caster, spell, soul=soul)
        self.assertEqual(caster["mana_current"], state["mana_current"] - cost)
        self.assertEqual(caster["last_school"], spell["school"])
        self.assertEqual((caster["pepel"], caster["ten"], spell["cd_left"]), (5, 5, 3))
        self.assertFalse(caster["soul_flame_boost"])
        self.assertTrue(caster["mana_reserve_armed"])
        after = deepcopy(caster)
        with self.assertRaisesRegex(ValueError, "перезарядке"):
            e.spend_spell_resources(caster, spell)
        self.assertEqual(caster, after)
        restored = restore_kalista(record, remainder)
        for field in ("turn_order", "turn_serial", "current_turn", "positions", "map_revision"):
            self.assertEqual(restored[field], state[field])

    def test_public_casts_use_the_participant_spellbook_and_personal_resources(self):
        for mass in (False, True):
            with self.subTest(mass=mass):
                state = combat_fixture()
                caster = extract_kalista(state)[0]["fields"]
                state["test_caster"] = caster
                state["mana_current"] = 0
                caster["pepel_empower"] = True
                spell = caster["spells"][0]
                spell.update(reach="Любая", gives="pepel", cd_max=2, cd_left=0)
                if mass:
                    spell.update(area_shape="cone", cone_length_m=8., cone_angle_deg=60.)
                mana = caster["mana_current"]
                raw = spell_damage(caster, spell)
                loss = e.spell_damage_preview(caster, spell, state["enemies"][0], raw)["hp_loss"]
                lookup = e.participant

                def resolve(data, token):
                    return data["test_caster"] if token == "player" else lookup(data, token)

                with patch.object(e, "participant", side_effect=resolve), patch.object(e.random, "random", return_value=.99):
                    if mass:
                        cast_area_spell(state, spell, [1, 0])
                    else:
                        e.cast_spell(state, spell, "enemy:1")
                caster = state["test_caster"]
                self.assertEqual(caster["mana_current"], mana - spell["mana"])
                self.assertEqual(caster["spells"][0]["cd_left"], 2)
                self.assertFalse(caster["pepel_empower"])
                self.assertEqual(state["mana_current"], 0)
                self.assertEqual([target["hp"] for target in state["enemies"]],
                                 [5000 - loss, 5000 - loss if mass else 5000])
                self.assertEqual(len(state["turn_actions"]), 1)

    def test_late_cast_error_does_not_publish_damage_or_spent_resources(self):
        for mass in (False, True):
            with self.subTest(mass=mass):
                state = combat_fixture()
                spell = state["spells"][0]
                spell.update(reach="Любая")
                if mass:
                    spell.update(area_shape="cone", cone_length_m=8., cone_angle_deg=60.)
                before = deepcopy(state)
                with patch.object(e, "roll_spell_effects", side_effect=ValueError("test")) as after_hit:
                    with self.assertRaisesRegex(ValueError, "test"):
                        if mass:
                            cast_area_spell(state, spell, [1, 0])
                        else:
                            e.cast_spell(state, spell, "enemy:1")
                after_hit.assert_called_once()
                self.assertEqual(state, before)


if __name__ == "__main__":
    main()
