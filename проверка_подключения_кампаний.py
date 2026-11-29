from kalista_auth import Identity
from copy import deepcopy
from pathlib import Path
from shutil import copyfile
from tempfile import TemporaryDirectory
from unittest import TestCase, main
from unittest.mock import patch

from streamlit.testing.v1 import AppTest

from kalista_campaigns import ActiveCampaign, CampaignChanged, CampaignSelection, create_campaign
from kalista_engine import DEFAULT, imported_friend, migrate, participant
from kalista_storage import StaleState, read_state, revision, write_state


class CampaignIntegrationTests(TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.base = Path(directory.name)
        self.script = self.base / "kalista_app.py"
        copyfile(Path(__file__).with_name(self.script.name), self.script)
        self.legacy = self.base / "kalista_save.json"
        self.root = self.base / "campaigns"
        self.selection = CampaignSelection(self.legacy, self.root)

    def game(self, label):
        data = migrate(deepcopy(DEFAULT))
        data["name"] = f"Калиста {label}"
        data["ally"] = imported_friend()
        data["ally"]["name"] = f"Союзник {label}"
        return data

    def app(self, role="gm"):
        app = AppTest.from_file(str(self.script))
        app.secrets["access"] = {"gm_password": "g", "player_password": "p"}
        app.session_state["_identity"] = Identity(role, role)
        self.run_app(app)
        return app

    def run_app(self, app):
        app.run()
        self.assertFalse(list(app.exception))

    def button(self, app, label):
        return next(button for button in app.button if button.label == label)

    def choose(self, app, campaign, *, confirmed=True, submit="Переключить кампанию"):
        app.selectbox(key="campaign_choice").set_value(campaign or "Калиста")
        app.checkbox(key="campaign_confirm").set_value(confirmed)
        self.button(app, submit).click()
        self.run_app(app)

    def test_legacy_load_and_save(self):
        write_state(self.legacy, self.game("старая"), revision(""), migrate)
        gm = self.app()
        self.assertEqual(participant(gm.session_state["data"], "player")["name"], "Калиста старая")
        gm.toggle(key="_edit_mode").set_value(True)
        self.run_app(gm)
        participant(gm.session_state["data"], "player")["gold"] += 1
        self.button(gm, "💾 Сохранить").click()
        self.run_app(gm)
        self.assertEqual(participant(read_state(self.legacy)[0], "player")["gold"], DEFAULT["gold"] + 1)
        self.assertFalse(self.selection.marker.exists())
        self.assertFalse(self.root.exists())

    def test_switch_save_restart_and_follow_from_player(self):
        first = create_campaign(self.root, self.game("первая"))
        second = create_campaign(self.root, self.game("вторая"))
        gm = self.app()
        player = self.app("player")
        legacy = self.legacy.read_bytes()
        self.choose(gm, first, confirmed=False)
        self.assertEqual(self.selection.read(), ActiveCampaign())
        self.choose(gm, first, submit="Отменить")
        self.assertEqual(self.selection.read(), ActiveCampaign())
        self.choose(gm, first)
        self.run_app(player)
        self.assertEqual(player.session_state["_active_campaign"], gm.session_state["_active_campaign"])
        self.assertTrue(any("Союзник первая" in item.value for item in player.markdown))

        participant(gm.session_state["data"], "player")["gold"] += 7
        self.run_app(gm)
        self.assertFalse(any(item.key == "campaign_choice" for item in gm.selectbox))
        self.button(gm, "Сохранить текущие правки").click()
        self.run_app(gm)
        player.toggle(key="_edit_mode").set_value(True)
        player.radio(key="player_section").set_value("Заметки")
        self.run_app(player)
        player.text_area(key="ps_notes").set_value("Черновик первой кампании")
        self.button(player, "Сохранить заметки").click()
        self.choose(gm, second)
        self.run_app(player)
        self.assertEqual(player.radio(key="player_section").value, "Обзор")
        for campaign in (first, second):
            data, _ = read_state(self.selection.save_path(campaign))
            self.assertNotEqual(participant(data, "ally")["sheet_profile"]["notes"], "Черновик первой кампании")
        self.assertTrue(any("Союзник вторая" in item.value for item in player.markdown))
        self.assertEqual(participant(gm.session_state["data"], "player")["name"], "Калиста вторая")
        self.assertEqual(participant(gm.session_state["data"], "player")["gold"], DEFAULT["gold"])

        restarted = self.app()
        self.assertEqual(restarted.session_state["_active_campaign"], self.selection.read())
        self.choose(restarted, first)
        self.assertEqual(participant(restarted.session_state["data"], "player")["gold"], DEFAULT["gold"] + 7)
        self.assertEqual(self.legacy.read_bytes(), legacy)
        self.choose(restarted, None)
        self.assertEqual(self.selection.read().campaign_id, None)
        self.assertEqual(participant(restarted.session_state["data"], "player")["gold"], DEFAULT["gold"])

    def test_active_combat_blocks_stale_selector(self):
        other = create_campaign(self.root, self.game("другая"))
        original = self.game("старая")
        write_state(self.legacy, original, revision(""), migrate)
        gm = self.app()
        original, rev = read_state(self.legacy)
        original["combat_active"] = True
        write_state(self.legacy, original, rev, migrate)
        self.choose(gm, other)
        self.assertTrue(any("Во время боя" in item.value for item in gm.error))
        self.assertEqual(self.selection.read(), ActiveCampaign())
        current_gm = self.app()
        self.assertFalse(any(item.key == "campaign_choice" for item in current_gm.selectbox))

    def test_invalid_selection_and_failed_writes_preserve_saves(self):
        first = create_campaign(self.root, self.game("первая"))
        second = create_campaign(self.root, self.game("вторая"))
        active = self.selection.switch(self.selection.read(), first)
        first_path = self.selection.save_path(first)
        second_path = self.selection.save_path(second)
        original = first_path.read_bytes(), second_path.read_bytes()
        with self.assertRaises(ValueError):
            self.selection.switch(active, "../outside")
        with patch("kalista_campaigns.atomic_text", side_effect=OSError("test")):
            with self.assertRaises(OSError):
                self.selection.switch(active, second)
        self.assertEqual(self.selection.read(), active)
        with self.selection.current(active) as path:
            with self.assertRaises(StaleState):
                write_state(path, self.game("изменённая"), revision(""), migrate)
        with self.selection.current(active) as path:
            state, rev = read_state(path)
            participant(state, "player")["gold"] += 1
            with patch("kalista_storage.atomic_text", side_effect=OSError("test")):
                with self.assertRaises(OSError):
                    write_state(path, state, rev, migrate)
        other = self.selection.switch(active, second)
        returned = self.selection.switch(other, first)
        self.assertNotEqual(active, returned)
        with self.assertRaises(CampaignChanged), self.selection.current(active):
            self.fail("Stale activation accepted")
        self.selection.marker.write_text("{bad json", encoding="utf-8")
        gm = self.app()
        self.assertTrue(any("Выбор кампании не загружен" in item.value for item in gm.error))
        self.assertEqual((first_path.read_bytes(), second_path.read_bytes()), original)
        self.assertFalse(self.legacy.exists())


if __name__ == "__main__":
    main()
