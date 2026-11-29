from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, main
from uuid import uuid4

from kalista_campaigns import CampaignSelection, campaign_save_path, create_campaign
from kalista_characters import REGISTRY_FIELD, get_mutable_character
from kalista_engine import DEFAULT, actor_target, actor_token, imported_friend, migrate, start_combat
from kalista_storage import read_state, write_state


class MutableCharacterTests(TestCase):
    def setUp(self):
        initial = deepcopy(DEFAULT)
        initial["ally"] = imported_friend()
        self.data = migrate(initial)
        self.campaign_id = uuid4().hex
        self.character_id = "legacy:companion"

    def resolve(self):
        return get_mutable_character(
            self.data, self.character_id,
            state_campaign_id=self.campaign_id, active_campaign_id=self.campaign_id,
        )

    def test_mutations_share_exact_ally_object(self):
        registry = deepcopy(self.data[REGISTRY_FIELD])
        ally = self.resolve()
        self.assertEqual(ally["name"], "Шеогарат")
        self.assertIs(ally, self.data["ally"])
        self.assertIs(ally, self.resolve())
        initial_hp = ally["hp"]
        ally["hp"] -= 7
        self.assertEqual(self.data["ally"]["hp"], initial_hp - 7)
        self.data["ally"]["hp"] -= 3
        self.assertEqual(self.resolve()["hp"], initial_hp - 10)
        self.assertEqual(self.data[REGISTRY_FIELD], registry)
        self.assertNotIn("characters", self.data)

    def test_campaign_scope_and_legacy_scope(self):
        with self.assertRaisesRegex(ValueError, "другой кампании"):
            get_mutable_character(
                self.data, self.character_id,
                state_campaign_id=self.campaign_id, active_campaign_id=uuid4().hex,
            )
        with self.assertRaisesRegex(ValueError, "другой кампании"):
            get_mutable_character(
                self.data, self.character_id,
                state_campaign_id=None, active_campaign_id=self.campaign_id,
            )
        with self.assertRaisesRegex(ValueError, "Неверный ID кампании"):
            get_mutable_character(
                self.data, self.character_id, state_campaign_id="invalid", active_campaign_id="invalid",
            )
        self.assertIs(get_mutable_character(
            self.data, self.character_id, state_campaign_id=None, active_campaign_id=None,
        ), self.data["ally"])

    def test_active_battle_links_survive_access_and_save(self):
        start_combat(self.data)
        queue = deepcopy(self.data["turn_order"])
        actor = next(entry for entry in self.data["turn_order"] if actor_token(entry) == "ally")
        ally = self.resolve()
        self.assertIs(actor_target(self.data, actor), ally)
        self.assertIn("ally", self.data["positions"])
        ally["hp"] -= 10
        self.assertEqual(self.data["turn_order"], queue)

        with TemporaryDirectory() as directory:
            base = Path(directory)
            root = base / "campaigns"
            campaign_id = create_campaign(root, self.data)
            self.campaign_id = campaign_id
            path = campaign_save_path(root, campaign_id)
            self.data, revision = read_state(path)
            selection = CampaignSelection(base / "kalista_save.json", root)
            active = selection.switch(selection.read(), campaign_id)
            ally = get_mutable_character(
                self.data, self.character_id,
                state_campaign_id=campaign_id, active_campaign_id=active.campaign_id,
            )
            ally["hp"] -= 5
            with selection.current(active) as save_path:
                write_state(save_path, self.data, revision, migrate)
            saved, _ = read_state(path)
            self.assertEqual(saved, self.data)
            reopened = migrate(saved)
            self.assertTrue(reopened["combat_active"])
            self.assertEqual(reopened["turn_order"], queue)
            saved_ally = get_mutable_character(
                reopened, self.character_id,
                state_campaign_id=campaign_id, active_campaign_id=active.campaign_id,
            )
            self.assertEqual(saved_ally, ally)
            self.assertIs(actor_target(reopened, actor), saved_ally)

    def test_unknown_or_missing_character_has_no_fallback(self):
        before = deepcopy(self.data)
        for character_id in ("missing", "legacy:hero", "ally"):
            with self.subTest(character_id=character_id), self.assertRaises(ValueError):
                get_mutable_character(
                    self.data, character_id,
                    state_campaign_id=self.campaign_id, active_campaign_id=self.campaign_id,
                )
        self.assertEqual(self.data, before)
        del self.data["ally"]
        with self.assertRaisesRegex(ValueError, "отсутствующего персонажа"):
            self.resolve()


if __name__ == "__main__":
    main()
