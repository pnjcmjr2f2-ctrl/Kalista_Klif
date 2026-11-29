from copy import deepcopy
from unittest import TestCase, main
from unittest.mock import patch

from kalista_character_fields import KALISTA_ROOT_FIELDS
from kalista_characters import HERO_ID, extract_kalista, restore_kalista
from kalista_engine import (
    DEFAULT, add_effect, end_combat, gen_enemy, imported_friend, migrate, start_combat,
)


def migrated_fixture():
    source = deepcopy(DEFAULT)
    source["ally"] = imported_friend()
    return migrate(source)


class KalistaExtractionTests(TestCase):
    def test_map_has_disjoint_categories_and_covers_default(self):
        fields = set().union(*KALISTA_ROOT_FIELDS.values())
        self.assertEqual(len(fields), sum(map(len, KALISTA_ROOT_FIELDS.values())))
        self.assertLessEqual(DEFAULT.keys(), fields)
        self.assertTrue({"hp_current", "mana_current", "xp", "level", "passives", "equipment",
                         "inventory", "effects", "player_turns_started", "portrait_url"}
                        <= KALISTA_ROOT_FIELDS["character"])

    def test_lossless_round_trip_with_active_battle_and_pending_loot(self):
        state = migrated_fixture()
        foe = gen_enemy(21, "Обычный", False, boss=True)
        foe.update(id=1, name="Проверочный противник", level=21, is_boss=True)
        state["enemies"] = [foe]
        start_combat(state)
        foe["hp"] = 0
        end_combat(state)
        start_combat(state)
        state.update(hp_current=117, mana_current=73, xp=321, last_school="Огонь",
                     mana_reserve_ticks=2, player_turns_started=3, pepel=4, ten=2)
        add_effect(state, dict(name="Проверочный щит", kind="shield", value=20, duration=2))
        state["ally"]["sheet_profile"]["notes"] = "Заметка Шеогарата"
        self.assertTrue(state["combat_active"])
        self.assertTrue(state["turn_order"])
        self.assertTrue(state["loot_batches"][0]["items"])
        self.assertFalse(state["loot_batches"][0]["items"][0]["recipient"])
        original = deepcopy(state)

        with patch("kalista_engine.recalc", side_effect=AssertionError("Unexpected recalc")):
            character, remainder = extract_kalista(state)
            restored = restore_kalista(character, remainder)
        self.assertEqual(state, original)
        self.assertEqual(restored, original)
        self.assertEqual(character["character_id"], HERO_ID)
        self.assertEqual(character["fields"], {
            key: state[key] for key in KALISTA_ROOT_FIELDS["character"] if key in state
        })
        self.assertEqual(remainder, {
            key: value for key, value in state.items() if key not in character["fields"]
        })
        self.assertEqual(remainder["ally"], original["ally"])
        self.assertEqual(remainder["character_registry"], original["character_registry"])
        self.assertEqual(remainder["battle_rewards"], original["battle_rewards"])
        self.assertEqual(remainder["loot_batches"], original["loot_batches"])

    def test_unknown_fields_and_independent_references(self):
        state = migrated_fixture()
        source_shared = {"details": [1, None, False]}
        state["extension"] = source_shared
        state["inventory"][0]["extension"] = source_shared
        legacy = dict(buffs="Старое усиление", debuffs="Старое ослабление",
                      concentration="Старая концентрация")
        state.update(legacy, notes="Личные заметки Калисты")
        record, remainder = extract_kalista(state)
        restored = restore_kalista(record, remainder)
        self.assertEqual(restored, state)
        self.assertEqual(record["fields"]["notes"], state["notes"])
        self.assertNotIn("notes", remainder)
        for key, value in legacy.items():
            self.assertEqual(remainder[key], value)
            self.assertNotIn(key, record["fields"])
        record["fields"]["inventory"][0]["extension"]["details"].clear()
        remainder["extension"]["details"].append("изменение")
        restored["ally"]["sheet_profile"]["notes"] = "другая заметка"
        restored["character_registry"][0]["controller_role"] = "player"
        self.assertEqual(source_shared["details"], [1, None, False])
        self.assertEqual(restored["extension"]["details"], [1, None, False])
        self.assertNotEqual(restored["ally"]["sheet_profile"]["notes"], state["ally"]["sheet_profile"]["notes"])
        self.assertEqual(state["character_registry"][0]["controller_role"], "gm")

    def test_damaged_state_and_conflicting_inputs_fail(self):
        state = migrated_fixture()
        record, remainder = extract_kalista(state)
        with self.assertRaisesRegex(ValueError, "Конфликт"):
            restore_kalista(record, dict(remainder, hp_current=12))
        with self.assertRaisesRegex(ValueError, "не в той части"):
            restore_kalista(dict(record, fields=dict(record["fields"], new_field=1)), remainder)
        with self.assertRaisesRegex(ValueError, "обязательные поля"):
            restore_kalista(dict(record, fields={}), remainder)
        with self.assertRaisesRegex(ValueError, "turn_order"):
            restore_kalista(record, dict(remainder, turn_order="повреждено"))
        with self.assertRaisesRegex(ValueError, "Неверная запись"):
            restore_kalista(dict(record, character_id="legacy:companion"), remainder)
        with self.assertRaisesRegex(ValueError, "реестр"):
            extract_kalista({key: value for key, value in state.items() if key != "character_registry"})
        with self.assertRaisesRegex(ValueError, "JSON"):
            extract_kalista(dict(state, extension=(1, 2)))
        with self.assertRaisesRegex(ValueError, "HP|hp_current"):
            extract_kalista(dict(state, hp_current="12"))
        self.assertEqual(restore_kalista(record, remainder), state)


if __name__ == "__main__":
    main()
