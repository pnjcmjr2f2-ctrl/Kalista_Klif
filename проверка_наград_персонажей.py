from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, main

from kalista_campaigns import campaign_save_path, create_campaign
from kalista_engine import DEFAULT, ELEMENTS, end_combat, imported_friend, migrate, participant, start_combat
from kalista_loot import assign_loot
from kalista_progression import xp_needed
from kalista_storage import StaleState, read_state, undo_state, write_state


def fixture():
    data = deepcopy(DEFAULT)
    data["ally"] = imported_friend()
    data = migrate(data)
    data["enemies"] = [{
        "id": 1, "name": "Противник", "level": 21, "hp": 100, "hp_max": 100,
        "armor": 0, "resists": dict.fromkeys(ELEMENTS, 0), "effects": [], "initiative": 1,
        "attack_damage": 10, "attack_type": "Физический", "is_boss": True,
    }]
    return migrate(data)


class CharacterRewardTests(TestCase):
    def test_xp_level_and_points_for_both_heroes(self):
        data = fixture()
        start_combat(data)
        characters = {
            "player": data,
            "ally": participant(data, "ally")["sheet_profile"],
        }
        before = {token: (hero["level"], hero["free_points"]) for token, hero in characters.items()}
        for hero in characters.values():
            hero["xp"] = xp_needed(hero["level"]) - 1

        participant(data, "enemy:1")["hp"] = 0
        end_combat(data)
        summary = {hero["token"]: hero for hero in data["last_battle_reward"]["heroes"]}
        self.assertEqual(set(summary), set(before))
        for token, (level, points) in before.items():
            actor = participant(data, token)
            hero = actor if token == "player" else actor["sheet_profile"]
            self.assertEqual(summary[token]["xp"], 482)
            self.assertEqual(summary[token]["free_points"], 4)
            self.assertEqual(hero["level"], level + 1)
            self.assertEqual(hero["xp"], 481)
            self.assertEqual(hero["free_points"], points + 4)

        reward = deepcopy(data["last_battle_reward"])
        batches = deepcopy(data["loot_batches"])
        self.assertEqual(len(batches), 1)
        self.assertEqual(len(batches[0]["items"]), 1)
        end_combat(data)
        self.assertEqual(data["last_battle_reward"], reward)
        self.assertEqual(data["loot_batches"], batches)
        for token, (level, points) in before.items():
            actor = participant(data, token)
            hero = actor if token == "player" else actor["sheet_profile"]
            self.assertEqual((hero["level"], hero["xp"], hero["free_points"]), (level + 1, 481, points + 4))

    def test_loot_assignment_persists_isolated_and_can_be_undone(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            first_id = create_campaign(root, fixture())
            second_id = create_campaign(root, fixture())
            first = campaign_save_path(root, first_id)
            second = campaign_save_path(root, second_id)
            other_before = second.read_bytes()
            data, revision = read_state(first)
            start_combat(data)
            participant(data, "enemy:1")["hp"] = 0
            end_combat(data)
            record, = data["loot_batches"][0]["items"]
            item = dict(id=record["id"], name="Запасной шлем", type="Броня", qty=1, desc="",
                        rarity="Обычный", use=None, gear=dict(
                            slot="Шлем", ally_bonuses={"Броня": 5}, root_bonuses={"armor": 5},
                        ))
            potion = dict(id="test-potion", name="Зелье", type="Расходник", qty=2, desc="",
                          rarity="Обычный", use={"kind": "heal", "value": 10})
            data["loot_batches"][0]["items"].append(dict(
                id=potion["id"], enemy=record["enemy"], item=potion, recipient="", discarded=False,
            ))
            pre_assignment = deepcopy(data)
            reward_revision = write_state(first, data, revision, migrate)

            assign_loot(data, record["id"], "ally", item)
            assign_loot(data, potion["id"], "ally")
            with self.assertRaisesRegex(ValueError, "уже выдана"):
                assign_loot(data, potion["id"], "ally")
            with self.assertRaises(StaleState):
                write_state(first, data, revision, migrate)
            assigned_revision = write_state(first, data, reward_revision, migrate)

            saved, _ = read_state(first)
            reopened = migrate(saved)
            self.assertEqual(reopened["last_battle_reward"], data["last_battle_reward"])
            self.assertEqual([entry["recipient"] for entry in reopened["loot_batches"][0]["items"]],
                             ["ally", "ally"])
            ally = participant(reopened, "ally")["sheet_profile"]
            self.assertTrue(any(gear["name"] == item["name"] and not gear["equipped"]
                                for gear in ally["equipment"]))
            self.assertTrue(any(entry["id"] == potion["id"] and entry["qty"] == 2
                                for entry in ally["inventory"]))
            self.assertEqual(participant(reopened, "player")["inventory"], participant(pre_assignment, "player")["inventory"])
            self.assertEqual(second.read_bytes(), other_before)
            restored, _ = undo_state(first, assigned_revision, migrate)
            self.assertEqual(restored, pre_assignment)
            self.assertEqual(second.read_bytes(), other_before)


if __name__ == "__main__":
    main()
