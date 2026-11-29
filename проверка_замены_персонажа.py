from kalista_auth import Identity
import json
from copy import deepcopy
from pathlib import Path
from shutil import copyfile
from tempfile import TemporaryDirectory
from unittest import TestCase, main
from unittest.mock import patch

from streamlit.testing.v1 import AppTest

from kalista_campaigns import CampaignSelection, create_campaign
from kalista_characters import REGISTRY_FIELD, demote_companion, demote_kalista, get_mutable_character
from kalista_engine import DEFAULT, actor_target, actor_token, imported_friend, migrate, start_combat
from kalista_storage import create_snapshot, read_state, write_state


class CharacterReplacementTests(TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        base = Path(temporary.name)
        self.script = base / "kalista_app.py"
        copyfile(Path(__file__).with_name(self.script.name), self.script)
        self.selection = CampaignSelection(base / "kalista_save.json", base / "campaigns")
        self.second = create_campaign(self.selection.root, DEFAULT)
        self.other = self.selection.save_path(self.second)
        self.other_bytes = self.other.read_bytes()

    def open_campaign(self, data, page="Отряд"):
        self.campaign_id = create_campaign(self.selection.root, data)
        self.path = self.selection.save_path(self.campaign_id)
        self.selection.switch(self.selection.read(), self.campaign_id)
        app = AppTest.from_file(str(self.script))
        app.secrets["access"] = {"gm_password": "g", "player_password": "p"}
        app.session_state["_identity"] = Identity("gm", "gm")
        app.session_state["_edit_mode"] = True
        app.session_state["page"] = page
        self.run_app(app)
        return app

    def run_app(self, app):
        app.run()
        self.assertFalse(list(app.exception))

    def ally(self, state):
        return get_mutable_character(
            state, "legacy:companion",
            state_campaign_id=self.campaign_id, active_campaign_id=self.selection.read().campaign_id,
        )

    def click(self, app, key):
        app.button(key=key).click()
        self.run_app(app)

    def upload(self, app, data):
        app.file_uploader[0].upload("save.json", json.dumps(data).encode())
        self.run_app(app)
        next(button for button in app.button if button.label == "Применить импорт").click()
        self.run_app(app)

    def test_sheet_load_replaces_ally_in_combat_and_undo_restores_original(self):
        data = migrate(deepcopy(DEFAULT))
        start_combat(data)
        app = self.open_campaign(data)
        before = deepcopy(app.session_state["data"])
        roster = [(actor_token(item), item["id"]) for item in before["turn_order"]]
        self.click(app, "friend_import")
        updated = app.session_state["data"]
        ally = self.ally(updated)
        self.assertEqual(ally["name"], "Шеогарат")
        self.assertEqual(updated[REGISTRY_FIELD], before[REGISTRY_FIELD])
        self.assertEqual([(actor_token(item), item["id"]) for item in updated["turn_order"]], roster)
        actor = next(item for item in updated["turn_order"] if actor_token(item) == "ally")
        self.assertIs(actor_target(updated, actor), ally)
        self.assertEqual(self.ally(read_state(self.path)[0]), ally)
        self.click(app, "party_undo")
        restored = app.session_state["data"]
        self.assertEqual(restored[REGISTRY_FIELD], before[REGISTRY_FIELD])
        self.assertEqual(self.ally(restored)["name"], self.ally(before)["name"])
        self.assertIsNot(self.ally(restored), ally)
        self.assertEqual(self.other.read_bytes(), self.other_bytes)

    def test_failed_sheet_load_does_not_install_unsaved_ally(self):
        app = self.open_campaign(DEFAULT)
        before = self.path.read_bytes()
        prior = deepcopy(self.ally(app.session_state["data"]))
        with patch("kalista_storage.write_state", side_effect=OSError("test")):
            self.click(app, "friend_import")
        self.assertTrue(any("Не удалось сохранить" in error.value for error in app.error))
        self.assertEqual(self.ally(app.session_state["data"]), prior)
        self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual(self.other.read_bytes(), self.other_bytes)

    def test_concurrent_write_prevents_stale_sheet_replacement(self):
        app = self.open_campaign(DEFAULT)
        current, revision = read_state(self.path)
        self.ally(current)["name"] = "Изменено другим сеансом"
        write_state(self.path, current, revision, migrate)
        self.click(app, "friend_import")
        self.assertTrue(any("Игра обновилась" in warning.value for warning in app.warning))
        self.assertEqual(self.ally(app.session_state["data"])["name"], "Изменено другим сеансом")
        self.assertEqual(self.ally(read_state(self.path)[0])["name"], "Изменено другим сеансом")
        self.assertEqual(self.other.read_bytes(), self.other_bytes)

    def test_invalid_import_old_import_and_current_snapshot(self):
        initial = deepcopy(DEFAULT)
        initial["ally"] = imported_friend()
        initial["ally"]["name"] = "До импорта"
        app = self.open_campaign(initial)
        snapshot_name = create_snapshot(self.path)
        before = self.path.read_bytes()
        current = read_state(self.path)[0]
        registry = deepcopy(current[REGISTRY_FIELD])
        damaged = deepcopy(current)
        damaged[REGISTRY_FIELD][1]["combat_token"] = "player"
        self.upload(app, damaged)
        self.assertTrue(any("Импорт отменён" in error.value for error in app.error))
        self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual(self.ally(app.session_state["data"])["name"], "До импорта")

        legacy = demote_kalista(demote_companion(current))
        legacy["ally"]["name"] = "Из старого файла"
        self.upload(app, legacy)
        loaded = app.session_state["data"]
        imported = self.ally(loaded)
        self.assertEqual(imported["name"], "Из старого файла")
        self.assertEqual(loaded[REGISTRY_FIELD], registry)
        self.assertEqual(loaded["schema_version"], 34)

        native = demote_companion(loaded)
        native["ally"]["name"] = "Из файла схемы 33"
        app.toggle(key="_edit_mode").set_value(True)
        self.run_app(app)
        self.upload(app, native)
        self.assertEqual(self.ally(app.session_state["data"])["name"], "Из файла схемы 33")
        self.assertEqual(read_state(self.path)[0]["character_registry"], registry)
        native = deepcopy(app.session_state["data"])
        self.ally(native)["name"] = "Из файла схемы 34"
        app.toggle(key="_edit_mode").set_value(True)
        self.run_app(app)
        self.upload(app, native)
        self.assertEqual(self.ally(app.session_state["data"])["name"], "Из файла схемы 34")

        app.toggle(key="_edit_mode").set_value(True)
        app.radio(key="page").set_value("Ведущий")
        self.run_app(app)
        app.selectbox(key="snapshot_choice").set_value(snapshot_name)
        self.click(app, "snapshot_restore")
        restored = app.session_state["data"]
        self.assertEqual(self.ally(restored)["name"], "До импорта")
        self.assertIsNot(self.ally(restored), imported)
        self.assertEqual(restored[REGISTRY_FIELD], registry)
        self.assertEqual(self.other.read_bytes(), self.other_bytes)


if __name__ == "__main__":
    main()
