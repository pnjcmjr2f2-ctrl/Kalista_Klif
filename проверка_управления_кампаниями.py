from kalista_auth import Identity
from pathlib import Path
from shutil import copyfile
from tempfile import TemporaryDirectory
from unittest import TestCase, main
from unittest.mock import patch
from uuid import UUID, uuid4

from streamlit.testing.v1 import AppTest

from kalista_campaigns import (
    DESCRIPTION_LIMIT, NAME_LIMIT, ActiveCampaign, CampaignInfo, CampaignSelection,
    campaign_catalog, campaign_save_path, create_named_campaign, list_campaigns,
)
from kalista_engine import DEFAULT, migrate, participant
from kalista_storage import read_state, revision, write_state


class CampaignManagementTests(TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.base = Path(temporary.name)
        self.root = self.base / "campaigns"
        self.legacy = self.base / "kalista_save.json"
        self.selection = CampaignSelection(self.legacy, self.root)

    def create(self, name="Туман", description="Тестовая кампания"):
        return create_named_campaign(self.root, uuid4().hex, name, description)

    def info(self, campaign_id):
        return next(info for info in campaign_catalog(self.root) if info.campaign_id == campaign_id)

    def test_create_duplicate_names_and_independent_saves(self):
        legacy = migrate(DEFAULT)
        legacy["gold"] += 100
        write_state(self.legacy, legacy, revision(""), migrate)
        old_bytes = self.legacy.read_bytes()
        first, second = self.create(), self.create()
        self.assertNotEqual(first, second)
        self.assertEqual(UUID(first).version, 4)
        self.assertEqual(self.info(first).name, self.info(second).name)
        self.assertIsNotNone(self.info(first).created_at)
        first_save = self.selection.save_path(first)
        state, rev = read_state(first_save)
        self.assertEqual(state["schema_version"], 34)
        self.assertEqual(participant(state, "player")["gold"], DEFAULT["gold"])
        participant(state, "player")["gold"] += 1
        write_state(first_save, state, rev, migrate)
        self.assertEqual(participant(read_state(self.selection.save_path(second))[0], "player")["gold"], DEFAULT["gold"])
        self.assertEqual(self.legacy.read_bytes(), old_bytes)
        self.assertEqual(self.selection.read(), ActiveCampaign())
        restarted = CampaignSelection(self.legacy, self.root)
        self.assertEqual(set(list_campaigns(restarted.root)), {first, second})

    def test_failed_creation_and_repeated_request(self):
        request = uuid4().hex
        for name, description in (("  ", ""), ("x" * (NAME_LIMIT + 1), ""),
                                  ("Туман", "x" * (DESCRIPTION_LIMIT + 1)), ("A\nB", "")):
            with self.subTest(name=name, description=description), self.assertRaises(ValueError):
                create_named_campaign(self.root, request, name, description)
        self.assertFalse(self.root.exists())

        with patch("kalista_campaigns._write_info", side_effect=OSError("test")):
            with self.assertRaises(OSError):
                create_named_campaign(self.root, request, "Туман")
        self.assertEqual(campaign_catalog(self.root), [])
        self.assertFalse((self.root / request).exists())
        self.assertFalse(list(self.root.glob(".creating-*")))
        self.assertEqual(create_named_campaign(self.root, request, "Туман"), request)
        path = self.selection.save_path(request)
        before = path.read_bytes()
        self.assertEqual(create_named_campaign(self.root, request, " Туман "), request)
        with self.assertRaises(ValueError):
            create_named_campaign(self.root, request, "Другое название")
        self.assertEqual(list_campaigns(self.root), [request])
        self.assertEqual(path.read_bytes(), before)

    def test_archive_restore_and_conflicting_operations(self):
        campaign = self.create()
        original = self.info(campaign)
        path = self.selection.save_path(campaign)
        state, rev = read_state(path)
        participant(state, "player")["gold"] += 1
        write_state(path, state, rev, migrate)
        files = {f.relative_to(path.parent): f.read_bytes() for f in path.parent.rglob("*")
                 if f.is_file() and f.name != "campaign.json"}
        active = self.selection.read()
        with self.assertRaises(ValueError):
            self.selection.set_archived(active, CampaignInfo(None, "Калиста"), True, confirmation="Калиста")
        with self.assertRaises(ValueError):
            self.selection.set_archived(active, original, True, confirmation="Другое")
        with patch("kalista_campaigns.atomic_text", side_effect=OSError("test")):
            with self.assertRaises(OSError):
                self.selection.set_archived(active, original, True, confirmation=original.name)
        self.assertEqual(self.info(campaign), original)
        self.selection.set_archived(active, original, True, confirmation=original.name)
        archived = self.info(campaign)
        self.assertTrue(archived.archived)
        self.assertEqual(list_campaigns(self.root), [])
        with self.assertRaises(ValueError):
            self.selection.switch(active, campaign)
        with self.assertRaises(ValueError):
            self.selection.set_archived(active, original, True, confirmation=original.name)
        self.selection.set_archived(active, archived, False)
        with self.assertRaises(ValueError):
            self.selection.set_archived(active, archived, False)
        self.assertEqual(list_campaigns(self.root), [campaign])
        active = self.selection.switch(active, campaign)
        with self.assertRaises(ValueError):
            self.selection.set_archived(active, self.info(campaign), True, confirmation=original.name)
        self.assertEqual({rel: (path.parent / rel).read_bytes() for rel in files}, files)

    def test_symlink_metadata_and_storage_paths_are_rejected(self):
        campaign = self.create()
        save = self.selection.save_path(campaign)
        outside = self.base / "outside"
        outside.write_text("keep")
        info_file = save.with_name("campaign.json")
        info_file.unlink()
        info_file.symlink_to(outside)
        with self.assertRaises(ValueError):
            self.selection.save_path(campaign)
        info_file.unlink()
        lock = save.with_suffix(".json.lock")
        lock.unlink()
        lock.symlink_to(outside)
        with self.assertRaises(ValueError):
            campaign_save_path(self.root, campaign)
        self.assertEqual(outside.read_text(), "keep")

    def app(self, role):
        script = self.base / "kalista_app.py"
        copyfile(Path(__file__).with_name(script.name), script)
        app = AppTest.from_file(str(script))
        app.secrets["access"] = {"gm_password": "g", "player_password": "p"}
        app.session_state["_identity"] = Identity(role, role)
        self.run_app(app)
        return app

    def run_app(self, app):
        app.run()
        self.assertFalse(list(app.exception))

    def click(self, app, label):
        next(button for button in app.button if button.label == label).click()
        self.run_app(app)

    def test_management_page_and_stage_2a_selector(self):
        gm = self.app("gm")
        before = self.legacy.read_bytes()
        gm.radio(key="page").set_value("Управление кампаниями")
        self.run_app(gm)
        next(item for item in gm.text_input if item.label == "Название кампании").set_value("Туманы")
        next(item for item in gm.text_input if item.label == "Краткое описание").set_value("Новая игра")
        self.click(gm, "Создать кампанию")
        campaign, = campaign_catalog(self.root)
        self.assertTrue(any(item.value == "Туманы" for item in gm.text))
        self.assertEqual(self.selection.read(), ActiveCampaign())

        confirmation = next(item for item in gm.text_input if item.label.startswith("Введите название"))
        confirmation.set_value("ошибка")
        self.click(gm, "Архивировать кампанию")
        self.assertFalse(self.info(campaign.campaign_id).archived)
        next(item for item in gm.text_input if item.label.startswith("Введите название")).set_value("Туманы")
        self.click(gm, "Архивировать кампанию")
        self.assertTrue(self.info(campaign.campaign_id).archived)
        self.assertFalse(any(button.key and button.key.startswith(f"play_{campaign.campaign_id}_")
                             for button in gm.button))
        self.click(gm, "Восстановить кампанию")
        self.assertEqual(self.legacy.read_bytes(), before)

        gm.radio(key="page").set_value("Обзор")
        self.run_app(gm)
        gm.selectbox(key="campaign_choice").set_value(campaign.campaign_id)
        gm.checkbox(key="campaign_confirm").set_value(True)
        self.click(gm, "Переключить кампанию")
        self.assertEqual(self.selection.read().campaign_id, campaign.campaign_id)
        gm.radio(key="page").set_value("Управление кампаниями")
        self.run_app(gm)
        self.assertFalse(any(button.label == "Архивировать кампанию" for button in gm.button))
        gm.checkbox(key="campaign_management_switch_confirm").set_value(True)
        gm.button(key="play_None_None").click()
        self.run_app(gm)
        self.assertIsNone(self.selection.read().campaign_id)
        player = self.app("player")
        self.assertFalse(any("Управление кампаниями" in radio.options for radio in player.radio))


if __name__ == "__main__":
    main()
