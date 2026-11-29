from contextlib import contextmanager
from copy import deepcopy
from unittest import TestCase, main
from unittest.mock import patch

import kalista_characters as characters
import kalista_engine as engine


def fixture():
    source = deepcopy(engine.DEFAULT)
    source["ally"] = engine.imported_friend()
    state = engine.migrate(source)
    state["initiative_overrides"] = {"player": 100, "ally": 20}
    engine.start_combat(state)
    caster = engine.participant(state, "player")
    caster.update(ten_invis=True, ten_invis_turn_starts_left=1, ten_resist_boost=1,
                  player_turns_started=2, movement_used=True, defensive_stance=True,
                  mana_current=100, mana_max=1000, mana_regen=10, mana_reserve_armed=True,
                  mana_reserve_ticks=0)
    caster["actions"] = [engine.action_template("Действие", cooldown=2, cooldown_left=2)]
    caster["spells"][0]["cd_left"] = 2
    engine.add_effect(caster, dict(kind="shield", name="Щит", value=20, duration=2))
    return state


@contextmanager
def placement(state, detached):
    if not detached:
        yield state
        return
    record, campaign = characters.extract_kalista(state)
    slot = ("test_kalista",)
    campaign[slot[0]] = record["fields"]
    hero = next(item for item in campaign[characters.REGISTRY_FIELD]
                if item["character_id"] == characters.HERO_ID)
    hero["legacy_slot"] = list(slot)
    # Configure only the storage location. Registry validation, slot traversal,
    # participant/participants and the whole turn flow run normally.
    with patch.dict(characters._LEGACY_CHARACTERS, {characters.HERO_ID: ("gm", "player", slot)}):
        yield campaign


class KalistaTurnTests(TestCase):
    def test_start_of_turn_with_root_and_detached_character(self):
        for detached in (False, True):
            with self.subTest(detached=detached), placement(fixture(), detached) as state:
                caster = engine.participant(state, "player")
                self.assertIs(caster, state["test_kalista"] if detached else state)
                self.assertIs(dict(engine.participants(state))["player"], caster)
                turn = state["turn_serial"]
                messages = engine.begin_actor_turn(state)
                self.assertEqual(state["turn_serial"], turn + 1)
                self.assertEqual(caster["player_turns_started"], 3)
                self.assertFalse(caster["ten_invis"])
                self.assertEqual((caster["ten_invis_turn_starts_left"], caster["ten_resist_boost"]), (0, 0))
                self.assertFalse(caster["movement_used"])
                self.assertFalse(caster["defensive_stance"])
                self.assertEqual(caster["actions"][0]["cooldown_left"], 1)
                self.assertEqual(caster["spells"][0]["cd_left"], 2)
                self.assertEqual(caster["mana_current"], 100)
                self.assertEqual(len(messages), 2)
                if detached:
                    self.assertNotIn("player_turns_started", state)
                    self.assertNotIn("mana_current", state)

    def test_round_end_is_applied_once_and_preserves_queue_and_map(self):
        source = fixture()
        results = []
        for detached in (False, True):
            with self.subTest(detached=detached), placement(deepcopy(source), detached) as state:
                caster = engine.participant(state, "player")
                state["current_turn"] = 1  # End the companion's turn to enter a new round.
                order = deepcopy(state["turn_order"])
                positions = deepcopy(state["positions"])
                messages = engine.advance_turn(state)
                self.assertEqual(state["round"], source["round"] + 1)
                self.assertEqual(state["current_turn"], 0)
                self.assertEqual(state["turn_order"], order)
                self.assertEqual(state["positions"], positions)
                self.assertEqual(caster["mana_current"], 115)
                self.assertEqual(caster["mana_reserve_ticks"], 2)
                self.assertEqual(caster["spells"][0]["cd_left"], 1)
                self.assertEqual(caster["actions"][0]["cooldown_left"], 1)
                self.assertEqual(caster["effects"][0]["duration"], 1)
                self.assertEqual(caster["player_turns_started"], 3)
                self.assertEqual(state["turn_serial"], source["turn_serial"] + 1)
                self.assertEqual(sum(msg.startswith("Регенерация маны") for msg in messages), 1)
                results.append((caster["effects"], messages))
        self.assertEqual(*results)


if __name__ == "__main__":
    main()
