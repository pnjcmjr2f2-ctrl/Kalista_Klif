from copy import deepcopy
from unittest import TestCase, main

import kalista_engine as engine
from проверка_ходов_калисты import placement


def fixture():
    source = deepcopy(engine.DEFAULT)
    source["ally"] = engine.imported_friend()
    source["enemies"] = [{
        "id": 1, "name": "Противник", "level": 21, "hp": 100, "hp_max": 100,
        "armor": 0, "resists": dict.fromkeys(engine.ELEMENTS, 0), "initiative": 1,
        "attack_damage": 10, "attack_type": "Физический",
    }]
    state = engine.migrate(source)
    engine.recalc(state)
    caster = engine.participant(state, "player")
    caster.update(hp_current=120, mana_current=100, player_turns_started=7,
                  eye_damage_boost=True, defensive_stance=True, eye_used=True, movement_used=True,
                  crit_boost_active=True, soul_flame_boost=True, pepel=3, ten=2)
    caster["passives"]["cold_calculation"]["used"] = True
    caster["spells"][0]["cd_left"] = 2
    caster["actions"] = [engine.action_template("Действие", cooldown=2, cooldown_left=2)]
    state["initiative_overrides"] = {"player": 100}
    engine.add_effect(caster, dict(kind="shield", name="Щит", value=20, duration=2), 7)
    engine.add_effect(caster, dict(kind="dot", name="ДоТ", value=2, duration=3), 7)
    return state


class KalistaBattleCycleTests(TestCase):
    def test_lifecycle_and_repeat_in_both_placements(self):
        for detached in (False, True):
            with self.subTest(detached=detached), placement(fixture(), detached) as state:
                positions = deepcopy(state["positions"])
                caster = engine.participant(state, "player")
                before = deepcopy(caster)
                engine.start_combat(state)
                self.assertTrue(state["combat_active"])
                self.assertEqual(engine.actor_token(engine.get_current_actor(state)), "player")
                self.assertEqual([hero["token"] for hero in state["battle_rewards"]["party"]],
                                 ["player", "ally"])
                self.assertEqual(caster["player_turns_started"], 1)
                self.assertFalse(any(caster[key] for key in (
                    "eye_damage_boost", "defensive_stance", "eye_used", "movement_used",
                )))
                self.assertTrue(caster["crit_boost_active"])
                self.assertEqual([effect["applied_round"] for effect in caster["effects"]], [0, 0])
                self.assertEqual(caster["actions"][0]["cooldown_left"], 1)
                self.assertEqual(caster["spells"][0]["cd_left"], 2)

                engine.participant(state, "enemy:1")["hp"] = 0
                engine.end_combat(state)
                caster = engine.participant(state, "player")
                self.assertFalse(state["combat_active"])
                self.assertEqual(state["turn_order"], [])
                self.assertEqual(state["positions"], positions)
                self.assertEqual(caster["xp"], before["xp"] + 96)
                self.assertEqual(caster["player_turns_started"], 0)
                self.assertFalse(caster["crit_boost_active"])
                self.assertFalse(caster["passives"]["cold_calculation"]["used"])
                self.assertEqual([effect["kind"] for effect in caster["effects"]], ["dot"])
                self.assertEqual(caster["effects"][0]["duration"], 3)

                engine.start_combat(state)
                caster = engine.participant(state, "player")
                self.assertEqual(caster["player_turns_started"], 1)
                self.assertFalse(caster["crit_boost_active"])
                engine.end_combat(state)
                caster = engine.participant(state, "player")
                self.assertEqual(caster["xp"], before["xp"] + 96)
                self.assertEqual(caster["player_turns_started"], 0)
                self.assertEqual(caster["spells"][0]["cd_left"], 2)
                for key in ("hp_current", "mana_current", "base_stats", "equipment", "inventory",
                            "level", "pepel", "ten", "soul_flame_boost"):
                    self.assertEqual(caster[key], before[key], key)
                self.assertEqual([effect["kind"] for effect in caster["effects"]], ["dot"])
                self.assertEqual(state["positions"], positions)
                if detached:
                    self.assertNotIn("player_turns_started", state)
                    self.assertNotIn("crit_boost_active", state)
                    self.assertNotIn("skill_points", state)


if __name__ == "__main__":
    main()
