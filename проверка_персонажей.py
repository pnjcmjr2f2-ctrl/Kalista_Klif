from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, main

from kalista_campaigns import campaign_save_path, create_campaign
from kalista_characters import get_character, list_characters
from kalista_engine import DEFAULT, imported_friend, migrate, participant
from kalista_storage import read_state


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


if __name__ == "__main__":
    main()
