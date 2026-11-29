from kalista_auth import Identity
from copy import deepcopy
from pathlib import Path
from shutil import copyfile
from tempfile import TemporaryDirectory
from unittest import TestCase, main

from streamlit.testing.v1 import AppTest

from kalista_campaigns import CampaignSelection, create_campaign
from kalista_characters import campaign_companion
from kalista_engine import DEFAULT, imported_friend, migrate
from kalista_player_model import edit_player_sheet, sheet_snapshot, use_player_item
from kalista_storage import StaleState, create_snapshot, read_state, restore_snapshot, write_state


class CompanionOperationTests(TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        base = Path(temporary.name)
        self.script = base / "kalista_app.py"
        copyfile(Path(__file__).with_name(self.script.name), self.script)
        legacy = base / "kalista_save.json"
        root = base / "campaigns"
        self.selection = CampaignSelection(legacy, root)
        data = deepcopy(DEFAULT)
        data["ally"] = imported_friend()
        data = migrate(data)
        data["ally"]["sheet_profile"]["inventory"].append({
            "id": "test-heal", "name": "Зелье", "type": "Расходник", "qty": 2,
            "desc": "", "rarity": "Обычный", "use": {"kind": "heal", "value": 5},
        })
        self.first = create_campaign(root, data)
        self.second = create_campaign(root, data)
        self.path = self.selection.save_path(self.first)
        self.other = self.selection.save_path(self.second)
        self.other_bytes = self.other.read_bytes()
        self.active = self.selection.switch(self.selection.read(), self.first)

    def app(self, role="player"):
        app = AppTest.from_file(str(self.script))
        app.secrets["access"] = {"gm_password": "g", "player_password": "p"}
        app.session_state["_identity"] = Identity(role, role)
        app.session_state["_edit_mode"] = True
        if role == "gm":
            app.session_state["page"] = "Отряд"
            app.session_state["friend_view"] = "Полный лист"
            app.session_state["party_sheet_section"] = "Заклинания и способности"
        return self.run_app(app)

    def run_app(self, app):
        app.run()
        self.assertFalse(list(app.exception))
        return app

    def click(self, app, *, key=None, label=None):
        if key is not None:
            app.button(key=key).click()
        else:
            next(button for button in app.button if button.label == label).click()
        self.run_app(app)

    def section(self, app, name):
        app.radio(key="player_section").set_value(name)
        self.run_app(app)

    def ally(self):
        saved, _ = read_state(self.path)
        return campaign_companion(saved, campaign_id=self.first)

    def snapshot(self, data, section):
        return sheet_snapshot(data, section, campaign_id=self.first)

    def test_sheet_hp_attributes_inventory_and_equipment(self):
        player = self.app()
        player.number_input(key="ps_hp").set_value(100)
        self.click(player, label="Сохранить ресурсы")
        self.assertEqual(self.ally()["hp"], 100)
        self.section(player, "Характеристики")
        strength = self.ally()["sheet_profile"]["base_stats"]["Сила"]
        self.click(player, key="ps_plus_Сила")
        self.assertEqual(self.ally()["sheet_profile"]["base_stats"]["Сила"], strength + 1)
        self.section(player, "Инвентарь")
        player.text_input(key="ps_item_new_name").set_value("Тестовый предмет")
        self.click(player, label="Добавить предмет")
        self.assertTrue(any(item["name"] == "Тестовый предмет"
                            for item in self.ally()["sheet_profile"]["inventory"]))
        self.click(player, key="ps_use_test-heal")
        self.assertEqual(self.ally()["hp"], 105)
        self.assertEqual(next(item["qty"] for item in self.ally()["sheet_profile"]["inventory"]
                              if item["id"] == "test-heal"), 1)
        self.section(player, "Снаряжение")
        prefix = "ps_gear_new_Резерв"
        player.text_input(key=prefix + "_name").set_value("Запасной щит")
        next(button for button in player.button if button.key == f"FormSubmitter:{prefix}-Сохранить снаряжение").click()
        self.run_app(player)
        self.assertTrue(any(item["name"] == "Запасной щит"
                            for item in self.ally()["sheet_profile"]["equipment"]))
        self.assertEqual(self.other.read_bytes(), self.other_bytes)

    def test_skill_buy_and_reset(self):
        player = self.app()
        self.section(player, "Заклинания и способности")
        starting = self.ally()["skill_points"]
        buy = next(button.key for button in player.button if (button.key or "").startswith("skill_buy_ally_"))
        self.click(player, key=buy)
        self.assertEqual(self.ally()["skill_points"], starting - 1)
        self.assertEqual(self.ally()["skill_ranks"], {buy.removeprefix("skill_buy_ally_"): 2})

        gm = self.app("gm")
        gm.checkbox(key="skill_reset_confirm_ally").set_value(True)
        self.run_app(gm)
        self.click(gm, key="skill_reset_ally")
        self.assertEqual(self.ally()["skill_points"], starting)
        self.assertEqual(self.ally()["skill_ranks"], {})
        self.assertEqual(self.other.read_bytes(), self.other_bytes)

    def test_switch_discards_pending_form_from_previous_campaign(self):
        player = self.app()
        before = self.path.read_bytes()
        player.number_input(key="ps_hp").set_value(10)
        next(button for button in player.button if button.label == "Сохранить ресурсы").click()
        self.selection.switch(self.active, self.second)
        self.run_app(player)
        self.assertEqual(player.session_state["_active_campaign"].campaign_id, self.second)
        self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual(self.other.read_bytes(), self.other_bytes)

    def test_conflicts_duplicate_items_and_restored_state(self):
        seen, rev = read_state(self.path)
        snapshot_name = create_snapshot(self.path)
        expected = self.snapshot(seen, "inventory")
        changed = use_player_item(seen, "test-heal", expected, campaign_id=self.first)
        new_rev = write_state(self.path, changed, rev, migrate)
        with self.assertRaises(StaleState):
            write_state(self.path, changed, rev, migrate)
        with self.assertRaisesRegex(ValueError, "Инвентарь изменился"):
            use_player_item(changed, "test-heal", expected, campaign_id=self.first)
        with self.assertRaisesRegex(ValueError, "раздел уже изменился"):
            edit_player_sheet(changed, "inventory", expected, expected, campaign_id=self.first)

        player = self.app()
        self.assertEqual(player.number_input(key="ps_hp").value, campaign_companion(changed, campaign_id=self.first)["hp"])
        restore_snapshot(self.path, snapshot_name, new_rev, migrate)
        self.click(player, key="ps_refresh")
        self.assertEqual(player.number_input(key="ps_hp").value, campaign_companion(seen, campaign_id=self.first)["hp"])
        player.number_input(key="ps_hp").set_value(80)
        self.click(player, label="Сохранить ресурсы")
        self.assertEqual(self.ally()["hp"], 80)
        self.assertEqual(self.snapshot(read_state(self.path)[0], "inventory"), expected)
        self.assertEqual(self.other.read_bytes(), self.other_bytes)


if __name__ == "__main__":
    main()
