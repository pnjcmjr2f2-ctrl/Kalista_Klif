import json
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, main

from kalista_campaigns import CampaignSelection, campaign_catalog, campaign_save_path, create_campaign
from kalista_characters import REGISTRY_FIELD, get_character, list_characters
from kalista_engine import LEGACY_SCHEMA_VERSION, DEFAULT, imported_friend, migrate, participant
from kalista_storage import read_state, write_state


class CharacterTests(TestCase):
    def setUp(self):
        self.data = migrate(deepcopy(DEFAULT))
        self.data["ally"] = imported_friend()

    def test_list_and_lookup(self):
        hero, companion = list_characters(self.data)
        self.assertEqual(hero.name, "Калиста Клиф")
        self.assertEqual(companion.name, "Шеогарат")
        self.assertEqual(get_character(self.data, hero.character_id), hero)
        self.assertEqual(get_character(self.data, companion.character_id), companion)

    def test_rename_keeps_ids(self):
        before = list_characters(self.data)
        self.data["name"] = self.data["ally"]["name"] = "Одно имя"
        after = list_characters(self.data)
        self.assertEqual([item.character_id for item in before], [item.character_id for item in after])
        self.assertNotEqual(after[0].character_id, after[1].character_id)
        self.assertEqual([item.name for item in after], ["Одно имя", "Одно имя"])

    def test_existing_data_is_unchanged(self):
        original = deepcopy(self.data)
        for character in list_characters(self.data):
            get_character(self.data, character.character_id)
        self.assertEqual(self.data, original)
        self.assertNotIn("characters", self.data)

    def test_controller_token_and_slot_are_distinct(self):
        hero, companion = list_characters(self.data)
        self.assertEqual((hero.controller_role, hero.combat_token, hero.legacy_slot),
                         ("gm", "player", ()))
        self.assertEqual((companion.controller_role, companion.combat_token, companion.legacy_slot),
                         ("player", "ally", ("ally",)))
        self.assertIs(participant(self.data, hero.combat_token), self.data)
        self.assertIs(participant(self.data, companion.combat_token), self.data["ally"])
        for character in (hero, companion):
            self.assertNotIn(character.character_id, (character.controller_role, character.combat_token))

    def test_independent_campaigns(self):
        other = deepcopy(self.data)
        other["name"] = "Другая героиня"
        other["ally"]["name"] = "Другой союзник"
        with TemporaryDirectory() as directory:
            root = Path(directory)
            first = create_campaign(root, self.data)
            second = create_campaign(root, other)
            first_data, _ = read_state(campaign_save_path(root, first))
            second_data, _ = read_state(campaign_save_path(root, second))
            first_characters = list_characters(first_data)
            second_names = ("Другая героиня", "Другой союзник")
            for character, second_name in zip(first_characters, second_names, strict=True):
                self.assertEqual(get_character(second_data, character.character_id).name, second_name)
                self.assertEqual(get_character(first_data, character.character_id).name, character.name)

    def test_unknown_id(self):
        for unknown in ("missing", "player", "ally", "gm", "Шеогарат"):
            with self.subTest(unknown=unknown), self.assertRaises(KeyError):
                get_character(self.data, unknown)


class RegistryTests(TestCase):
    def setUp(self):
        data = deepcopy(DEFAULT)
        data["ally"] = imported_friend()
        data["xp"] += 17
        data["inventory"][0]["qty"] += 3
        data["ally"]["sheet_profile"]["notes"] = "Запись игрока из сохранения"
        self.current = migrate(data)
        self.legacy = deepcopy(self.current)
        self.legacy["schema_version"] = 31
        del self.legacy[REGISTRY_FIELD]

    def test_legacy_migration_preserves_all_game_data(self):
        original = deepcopy(self.legacy)
        updated = migrate(self.legacy)
        self.assertEqual(updated["schema_version"], LEGACY_SCHEMA_VERSION)
        self.assertEqual(updated[REGISTRY_FIELD], [
            {"character_id": "legacy:hero", "legacy_slot": [],
             "controller_role": "gm", "combat_token": "player"},
            {"character_id": "legacy:companion", "legacy_slot": ["ally"],
             "controller_role": "player", "combat_token": "ally"},
        ])
        self.assertEqual(migrate(updated), updated)
        self.assertEqual(self.legacy, original)
        projection = {key: value for key, value in updated.items() if key != REGISTRY_FIELD}
        projection["schema_version"] = 31
        self.assertEqual(projection, original)

    def test_migration_reads_without_writing_and_persists_on_save(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "kalista_save.json"
            raw = json.dumps(self.legacy, ensure_ascii=False).encode()
            path.write_bytes(raw)
            saved, revision = read_state(path)
            updated = migrate(saved)
            self.assertEqual(path.read_bytes(), raw)
            written_revision = write_state(path, updated, revision, migrate)
            self.assertEqual(path.with_suffix(".json.bak").read_bytes(), raw)
            reopened, reopened_revision = read_state(path)
            self.assertEqual(reopened_revision, written_revision)
            self.assertEqual(reopened, updated)
            self.assertEqual(migrate(reopened), updated)

    def test_invalid_registries_fail_without_replacing_original(self):
        hero, companion = self.current[REGISTRY_FIELD]
        cases = {
            "missing": None,
            "wrong container": {},
            "omitted character": [hero],
            "duplicate ID": [hero, hero, companion],
            "duplicate token": [hero, companion, dict(hero, character_id="another", legacy_slot=None)],
            "wrong slot": [dict(hero, legacy_slot=["ally"]), companion],
            "wrong role": [dict(hero, controller_role="other"), companion],
            "unresolved token": [hero, companion, dict(hero, character_id="another",
                                                       legacy_slot=None, combat_token="enemy:999")],
        }
        with TemporaryDirectory() as directory:
            path = Path(directory) / "kalista_save.json"
            for case, registry in cases.items():
                with self.subTest(case=case):
                    damaged = deepcopy(self.current)
                    if case == "missing":
                        del damaged[REGISTRY_FIELD]
                    else:
                        damaged[REGISTRY_FIELD] = registry
                    raw = json.dumps(damaged, ensure_ascii=False).encode()
                    path.write_bytes(raw)
                    saved, revision = read_state(path)
                    with self.assertRaises(ValueError):
                        migrate(saved)
                    with self.assertRaises(ValueError):
                        write_state(path, self.current, revision, migrate)
                    self.assertEqual(path.read_bytes(), raw)

    def test_campaign_registries_remain_independent_after_archive(self):
        with TemporaryDirectory() as directory:
            base = Path(directory)
            root = base / "campaigns"
            first = create_campaign(root, self.legacy)
            second = create_campaign(root, self.legacy)
            first_path = campaign_save_path(root, first)
            second_path = campaign_save_path(root, second)
            other_bytes = second_path.read_bytes()
            data, revision = read_state(first_path)
            participant(data, "ally")["name"] = "Другое имя"
            data[REGISTRY_FIELD].reverse()
            write_state(first_path, data, revision, migrate)
            before = first_path.read_bytes()
            selection = CampaignSelection(base / "kalista_save.json", root)
            active = selection.read()
            original = next(info for info in campaign_catalog(root) if info.campaign_id == first)
            selection.set_archived(active, original, True, confirmation=original.name)
            archived = next(info for info in campaign_catalog(root) if info.campaign_id == first)
            selection.set_archived(active, archived, False)
            self.assertEqual(first_path.read_bytes(), before)
            self.assertEqual(second_path.read_bytes(), other_bytes)
            self.assertEqual(get_character(read_state(first_path)[0], "legacy:companion").name, "Другое имя")
            self.assertEqual(get_character(read_state(second_path)[0], "legacy:companion").name, "Шеогарат")


if __name__ == "__main__":
    main()
