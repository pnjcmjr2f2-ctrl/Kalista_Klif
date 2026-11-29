from kalista_auth import Identity
from copy import deepcopy
from pathlib import Path
from shutil import copyfile
from tempfile import TemporaryDirectory
from unittest import TestCase, main
from unittest.mock import patch

from streamlit.testing.v1 import AppTest

import kalista_engine as engine
from kalista_characters import COMPANION_ID, character_controller, register_character
from kalista_player_model import create_character_sheet, edit_player_sheet, sheet_snapshot, use_player_item
from kalista_storage import create_snapshot, load_current_state, restore_snapshot, revision, write_state


class CharacterFactoryTests(TestCase):
    def test_factory_editor_and_isolation(self):
        data = engine.migrate_save(engine.DEFAULT)
        potion = dict(id="tonic", name="Зелье", type="Расходник", qty=2,
                      desc="", use=dict(kind="mana", value=5))
        scout = create_character_sheet("Следопыт", base_stats={"Выносливость": 4},
                                       mana_max=20, mana_current=10, inventory=[potion],
                                       actions=[engine.action_template("Искра", amount=8)])
        mage = create_character_sheet("Лекарь", level=2, base_stats={"Интеллект": 15},
                                      actions=[engine.action_template("Лечение", kind="heal", amount=7)])
        self.assertEqual(scout["hp_max"], 60)
        self.assertEqual(mage["spell_power"], .03)
        for sheet, ident, token in ((scout, "scout", "character:one"), (mage, "mage", "character:two")):
            self.assertFalse(sheet.get("passives"))
            self.assertEqual(len(sheet["actions"]), 1)
            register_character(data, ident, sheet, combat_token=token, controller_role="gm")
        self.assertEqual(engine.migrate_save(data), data)
        unchanged = deepcopy(data)
        for args in ({"hp": 999}, {"mana_max": 10, "mana_current": 11},
                     {"actions": [engine.action_template("", amount=1)]},
                     {"base_stats": {"Выносливость": -1}}):
            with self.assertRaises(ValueError):
                create_character_sheet("Неверный", **args)
        with self.assertRaises(ValueError):
            register_character(data, "scout", mage, combat_token="character:other", controller_role="gm")
        self.assertEqual(data, unchanged)

        def edit(section, value):
            nonlocal data
            expected = sheet_snapshot(data, section, character_id="scout")
            data = edit_player_sheet(data, section, value, expected, character_id="scout")

        edited = sheet_snapshot(data, "attributes", character_id="scout")
        edited["base_stats"]["Выносливость"] = 5
        edit("attributes", edited)
        self.assertEqual(data["characters"]["scout"]["hp_max"], 70)
        gear = dict(id="helm", name="Шлем", rarity="Легендарный", slot="Шлем",
                    description="", bonuses={"Броня": 5}, equipped=True)
        edit("equipment", [gear])
        self.assertEqual(data["characters"]["scout"]["sheet_profile"]["equipment"][0]["growth"]["owner"],
                         "character:scout")
        edit("actions", [engine.action_template("Щит", kind="shield", amount=7, cooldown=2,
                                                cooldown_left=2)])
        edit("quests", [dict(id="q", name="Поручение", status="Активен", desc="Доставить письмо")])
        edit("notes", "Только для следопыта")
        expected = sheet_snapshot(data, "inventory", character_id="scout")
        data = use_player_item(data, "tonic", expected, character_id="scout")
        self.assertEqual(data["turn_actions"][-1]["source"], "character:one")
        self.assertEqual(data["recent_actions"][-1]["source"], "character:one")
        self.assertEqual(data["characters"]["scout"]["mana_current"], 15)
        with self.assertRaises(ValueError):
            use_player_item(data, "tonic", expected, character_id="scout")
        edit("rest", None)
        self.assertEqual(data["characters"]["scout"]["mana_current"], 20)
        self.assertEqual(data["characters"]["scout"]["actions"][0]["cooldown_left"], 0)
        self.assertEqual(data["characters"]["mage"], unchanged["characters"]["mage"])


    def test_requests_and_queue_are_scoped_to_character(self):
        state = engine.migrate_save(engine.DEFAULT)
        action = engine.action_template("Защита", kind="shield", amount=10, reach="Любая")
        actor = create_character_sheet("Мира", actions=[action])
        register_character(state, "mira", actor, combat_token="character:mira", controller_role="gm")
        token = "character:mira"
        engine.set_initiative(state, token, 999)
        engine.start_combat(state)
        request = dict(id="own", source=token, action_id=action["id"], action_name=action["name"],
                       victims=[token], critical=False, turn_serial=state["turn_serial"],
                       status="pending", message="")
        state["player_requests"] = [request, dict(request, id="other", source="ally")]
        identity = sheet_snapshot(state, "identity", character_id="mira")
        state = edit_player_sheet(state, "identity", dict(identity, name="Мира Лунная"),
                                  identity, character_id="mira")
        self.assertEqual(engine.get_current_actor(state)["name"], "Мира Лунная")
        engine.resolve_player_request(state, "own", True)
        self.assertEqual(state["player_requests"][0]["status"], "accepted")
        self.assertEqual(state["turn_actions"][-1]["source"], token)
        self.assertTrue(engine.participant(state, token)["effects"])
        actions = sheet_snapshot(state, "actions", character_id="mira")
        state = edit_player_sheet(state, "actions", actions, actions, character_id="mira")
        self.assertEqual(state["player_requests"][1]["status"], "pending")


class CharacterCreatorInterfaceTests(TestCase):
    def run_app(self, app):
        app.run()
        self.assertFalse(list(app.exception))

    def button(self, app, label):
        next(button for button in app.button if button.label == label).click()
        self.run_app(app)

    def app(self, role):
        app = AppTest.from_file(str(self.script), default_timeout=25)
        app.secrets["access"] = {"gm_password": "g", "player_password": "p"}
        app.session_state["_identity"] = Identity(role, role)
        if role == "gm":
            app.session_state["page"] = "Отряд"
            app.session_state["_edit_mode"] = True
        return app

    def test_create_edit_fight_reward_and_restart(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            self.script = root / "kalista_app.py"
            copyfile(Path(__file__).with_name(self.script.name), self.script)
            self.save = root / "kalista_save.json"
            state = engine.migrate(engine.DEFAULT)
            state["ally"] = engine.imported_friend()
            enemy = engine.gen_enemy(3, "Обычный", False)
            enemy.update(id=1, name="Страж", level=3, hp=5, hp_max=5, armor=0, initiative=1)
            state["enemies"] = [enemy]
            state = engine.migrate_save(state)
            write_state(self.save, state, revision(""), engine.migrate_save)

            gm = self.app("gm")
            self.run_app(gm)
            gm.toggle(key="party_create").set_value(True)
            self.run_app(gm)
            before_draft = self.save.read_bytes()
            gm.text_input(key="_character_creation:None:name").set_value("Мира")
            self.button(gm, "Подготовить черновик")
            self.assertEqual(self.save.read_bytes(), before_draft)
            character_id, token, _ = gm.session_state["_character_creation:None"]
            prefix = f"sheet:None:{character_id}:"
            gm.selectbox(key="_character_creation:None:section").set_value("Заклинания и способности")
            self.run_app(gm)
            gm.text_input(key=prefix+"ps_action_new_name").set_value("Молния")
            gm.number_input(key=prefix+"ps_action_new_amount").set_value(100)
            gm.selectbox(key=prefix+"ps_action_new_reach").set_value("Любая")
            self.button(gm, "Сохранить способность")
            concurrent, rev = load_current_state(self.save)
            concurrent["gm_notes"] = "Запись другой сессии"
            write_state(self.save, concurrent, rev, engine.migrate_save)
            stale_bytes = self.save.read_bytes()
            self.button(gm, "Создать персонажа")
            self.assertTrue(any("Игра изменилась" in message.value for message in gm.error))
            self.assertEqual(self.save.read_bytes(), stale_bytes)
            self.assertEqual(gm.session_state["_character_creation:None"][0], character_id)
            self.button(gm, "Обновить игру")
            self.button(gm, "Создать персонажа")
            self.assertEqual(gm.selectbox(key="party_character").value, character_id)
            controller_prefix = f"party_controller:None:{character_id}"
            gm.selectbox(key=controller_prefix+":choice").set_value(("player", "player"))
            self.button(gm, "Назначить контроллера")
            self.assertEqual(character_controller(load_current_state(self.save)[0], character_id)["role"], "player")
            page_key = f"party_sheet_section:None:{character_id}"
            gm.selectbox(key=page_key).set_value("Заметки")
            self.run_app(gm)
            gm.text_area(key=prefix+"ps_notes").set_value("Своя запись")
            self.button(gm, "Сохранить заметки")
            gm.selectbox(key="party_character").set_value(COMPANION_ID)
            self.run_app(gm)
            gm.selectbox(key="party_character").set_value(character_id)
            self.run_app(gm)
            self.assertEqual(gm.text_area(key=prefix+"ps_notes").value, "Своя запись")

            gm.radio(key="page").set_value("Бой")
            self.run_app(gm)
            gm.button(key="battle_start").click()
            self.run_app(gm)
            for _ in range(4):
                if engine.actor_token(engine.get_current_actor(gm.session_state["data"])) == token:
                    break
                gm.button(key="battle_next").click()
                self.run_app(gm)
            self.assertEqual(engine.actor_token(engine.get_current_actor(gm.session_state["data"])), token)
            action = engine.participant(gm.session_state["data"], token)["actions"][0]
            with patch.object(engine.random, "random", return_value=.99):
                gm.button(key=f"perform_{token}_{action['id']}").click()
                self.run_app(gm)
            self.assertEqual(engine.participant(gm.session_state["data"], "enemy:1")["hp"], 0)
            gm.button(key="battle_finish_visible").click()
            self.run_app(gm)

            from streamlit.runtime.memory_media_file_storage import MemoryMediaFileStorage

            restarted = self.app("gm")
            media = MemoryMediaFileStorage("/mock/media")
            with patch("streamlit.testing.v1.app_test.MemoryMediaFileStorage", return_value=media):
                self.run_app(restarted)
            disk, rev = load_current_state(self.save)
            export = next(button for button in restarted.get("download_button")
                          if "Экспорт сохранения" in button.proto.label)
            exported = root / "export.json"
            exported.write_bytes(media.get_file(export.proto.url.rsplit("/", 1)[-1]).content)
            self.assertEqual(load_current_state(exported)[0], disk)
            snapshot = create_snapshot(self.save)
            modified = deepcopy(disk)
            modified["characters"][character_id]["sheet_profile"]["notes"] = "Временная запись"
            rev = write_state(self.save, modified, rev, engine.migrate_save)
            self.assertEqual(restore_snapshot(self.save, snapshot, rev, engine.migrate_save), disk)
            self.assertEqual(disk["schema_version"], 34)
            self.assertEqual(disk["gm_notes"], "Запись другой сессии")
            self.assertEqual(len(disk["characters"]), 3)
            self.assertEqual(disk["characters"][character_id]["sheet_profile"]["notes"], "Своя запись")
            self.assertTrue(any(row["token"] == token and row["xp"] > 0
                                for row in disk["last_battle_reward"]["heroes"]))
            self.assertEqual(restarted.session_state["data"]["characters"][character_id],
                             disk["characters"][character_id])
            player = self.app("player")
            player.session_state["party_character"] = character_id
            self.run_app(player)
            self.assertFalse(any(button.label in ("Создать персонажа", "Назначить контроллера")
                                 for button in player.button))
            self.assertFalse(any(radio.key == "page" for radio in player.radio))


if __name__ == "__main__":
    main()
