from copy import deepcopy
from pathlib import Path
from shutil import copyfile
from tempfile import TemporaryDirectory
from unittest import TestCase, main
from unittest.mock import patch

from streamlit.testing.v1 import AppTest

import kalista_engine as engine
from kalista_auth import Identity, accounts, authenticate, password_key, reassign_character, require_character
from kalista_campaigns import CampaignSelection, create_campaign
from kalista_characters import character_controller
from kalista_direct import apply_player_action, finish_player_turn
from kalista_storage import load_current_state, revision, write_state


def access():
    return dict(gm_password="gm-test", player_password="old-test", players=[
        dict(id=ident, salt=salt.hex(), hash=password_key(secret, salt).hex())
        for ident, salt, secret in (("anna", b"a" * 16, "anna-test"), ("boris", b"b" * 16, "boris-test"))
    ])


class AuthorizationTests(TestCase):
    @classmethod
    def setUpClass(cls):
        cls.config = access()

    def test_credentials_and_configuration(self):
        config = deepcopy(self.config)
        registry = accounts(config)
        self.assertIsNone(authenticate(registry, "Игрок · anna", "boris-test"))
        self.assertIsNone(authenticate(registry, "gm", "gm-test"))
        self.assertEqual(authenticate(registry, "Ведущий", "gm-test"), Identity("gm", "gm"))
        self.assertEqual(authenticate(registry, "Игрок · Шеогарат", "old-test"), Identity("player", "player"))
        self.assertEqual(authenticate(registry, "Игрок · boris", "boris-test"), Identity("player", "boris"))
        config["players"].append(config["players"][0])
        with self.assertRaises(ValueError):
            accounts(config)
        malformed = deepcopy(self.config)
        malformed["players"][0]["salt"] = "00"
        with self.assertRaises(ValueError):
            accounts(malformed)

    def run_app(self, app):
        app.run()
        self.assertFalse(list(app.exception))

    def button(self, app, label):
        next(button for button in app.button if button.label == label).click()
        self.run_app(app)

    def login(self, app, label, password):
        app.selectbox(key="account_login").set_value(label)
        app.text_input(key="account_password").set_value(password)
        self.button(app, "Войти")

    def create_hero(self, app, name, controller):
        app.toggle(key="party_create").set_value(True)
        self.run_app(app)
        app.text_input(key="_character_creation:None:name").set_value(name)
        self.button(app, "Подготовить черновик")
        ident, token, _ = app.session_state["_character_creation:None"]
        prefix = f"sheet:None:{ident}:"
        app.selectbox(key="_character_creation:None:section").set_value("Заклинания и способности")
        self.run_app(app)
        app.text_input(key=prefix+"ps_action_new_name").set_value("Удар " + name)
        app.number_input(key=prefix+"ps_action_new_amount").set_value(5)
        app.selectbox(key=prefix+"ps_action_new_reach").set_value("Любая")
        self.button(app, "Сохранить способность")
        app.selectbox(key="_character_creation:None:controller").set_value(("player", controller))
        self.button(app, "Создать персонажа")
        return ident, token, prefix

    def test_two_players_battle_reassignment_and_cold_load(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            script = root / "kalista_app.py"
            copyfile(Path(__file__).with_name(script.name), script)
            save = root / "kalista_save.json"
            state = engine.migrate(engine.DEFAULT)
            enemy = engine.gen_enemy(3, "Обычный", False)
            enemy.update(id=1, name="Страж", level=3, hp=10, hp_max=10, armor=0, initiative=1)
            state["enemies"] = [enemy]
            state = engine.migrate_save(state)
            write_state(save, state, revision(""), engine.migrate_save)

            def client():
                app = AppTest.from_file(str(script), default_timeout=25)
                app.secrets["access"] = self.config
                self.run_app(app)
                return app

            gm = client()
            gm.session_state["_role"] = "gm"
            gm.session_state["_controller_id"] = "gm"
            self.run_app(gm)
            self.assertTrue(any(button.label == "Войти" for button in gm.button))
            self.login(gm, "Ведущий", "bad")
            self.assertTrue(any("Ключ не подходит" in x.value for x in gm.error))
            del gm.session_state["_login_after"]
            self.run_app(gm)
            self.login(gm, "Ведущий", "gm-test")
            gm.radio(key="page").set_value("Отряд")
            self.run_app(gm)
            aid, atoken, aprefix = self.create_hero(gm, "Мира", "anna")
            bid, btoken, bprefix = self.create_hero(gm, "Борис", "boris")
            a, b = client(), client()
            self.login(a, "Игрок · anna", "anna-test")
            self.login(b, "Игрок · boris", "boris-test")
            for app, prefix, secret in ((a, aprefix, "ANNA_PRIVATE"), (b, bprefix, "BORIS_PRIVATE")):
                app.toggle(key="_edit_mode").set_value(True)
                app.radio(key="player_section").set_value("Заметки")
                self.run_app(app)
                app.text_area(key=prefix+"ps_notes").set_value(secret)
                self.button(app, "Сохранить заметки")
            before_edit_stale = save.read_bytes()
            a.text_area(key=aprefix+"ps_notes").set_value("STALE_UNRELATED")
            self.button(a, "Сохранить заметки")
            self.assertTrue(any("Игра обновилась" in item.value for item in a.error))
            self.assertEqual(save.read_bytes(), before_edit_stale)
            self.button(a, "Обновить раздел")
            self.run_app(b)
            self.assertNotIn("BORIS_PRIVATE", str(a))
            self.assertNotIn("ANNA_PRIVATE", str(b))

            state, rev = load_current_state(save)
            with self.assertRaises(ValueError):
                require_character(state, Identity("player", "anna"), bid)
            with self.assertRaises(ValueError):
                reassign_character(state, Identity("player", "anna"), bid, "player", "anna")
            engine.set_initiative(state, atoken, 999)
            engine.set_initiative(state, btoken, 998)
            write_state(save, state, rev, engine.migrate_save)
            self.button(gm, "Обновить игру")
            gm.radio(key="page").set_value("Бой")
            self.run_app(gm)
            gm.button(key="battle_start").click()
            self.run_app(gm)
            start, _ = load_current_state(save)
            before = save.read_bytes()
            action = engine.participant(start, atoken)["actions"][0]
            with self.assertRaises(ValueError):
                apply_player_action(save, start, action["id"], ["enemy:1"], token=atoken, controller_id="boris")
            with self.assertRaises(ValueError):
                finish_player_turn(save, start, token=atoken, controller_id="boris")
            self.assertEqual(save.read_bytes(), before)
            for app in (a, b):
                app.radio(key="player_section").set_value("Бой")
                self.run_app(app)
            with patch.object(engine.random, "random", return_value=.99):
                self.button(a, "Применить действие")
                self.button(a, "Конец моего хода")
                self.run_app(b)
                self.button(b, "Применить действие")
            self.button(gm, "Обновить игру")
            gm.button(key="battle_finish_visible").click()
            self.run_app(gm)
            state, rev = load_current_state(save)
            self.assertEqual({atoken, btoken}, {row["token"] for row in state["last_battle_reward"]["heroes"]
                                               if row["token"] in {atoken, btoken}})
            a.radio(key="player_section").set_value("Заметки")
            self.run_app(a)
            a.text_area(key=aprefix+"ps_notes").set_value("STALE")
            submit = next(button for button in a.button if button.label == "Сохранить заметки")
            gm.radio(key="page").set_value("Отряд")
            self.run_app(gm)
            gm.selectbox(key="party_character").set_value(aid)
            self.run_app(gm)
            gm.selectbox(key=f"party_controller:None:{aid}:choice").set_value(("player", "boris"))
            self.button(gm, "Назначить контроллера")
            after = save.read_bytes()
            submit.click()
            self.run_app(a)
            self.assertEqual(save.read_bytes(), after)
            self.assertNotIn("ANNA_PRIVATE", str(a))

            cold, _ = load_current_state(save)
            self.assertEqual(character_controller(cold, aid)["id"], "boris")
            self.assertNotIn("STALE", save.read_text())
            self.button(a, "Выйти")
            self.assertNotIn("_identity", a.session_state)
            self.login(a, "Игрок · boris", "boris-test")
            a.radio(key="player_section").set_value("Заметки")
            self.run_app(a)
            self.assertEqual(set(a.selectbox(key="player_controlled_token").options), {"Мира", "Борис"})

            campaign_root = root / "campaigns"
            another = create_campaign(campaign_root, engine.DEFAULT)
            selection = CampaignSelection(save, campaign_root)
            selection.switch(selection.read(), another)
            self.run_app(a)
            self.assertNotIn("BORIS_PRIVATE", str(a))
            self.assertNotIn("ANNA_PRIVATE", str(a))


if __name__ == "__main__":
    main()
