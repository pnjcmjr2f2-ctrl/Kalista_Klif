from kalista_auth import Identity
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, main
from unittest.mock import patch

import kalista_engine as engine
from kalista_characters import (
    COMPANION_ID, assign_controller, character_controller, get_mutable_character,
    list_characters, register_character,
)
from kalista_direct import apply_player_action, finish_player_turn
from kalista_loot import assign_loot, settings
from kalista_map import ensure_positions
from kalista_storage import create_snapshot, load_current_state, restore_snapshot, revision, write_state

TOKEN = "character:scout"
CHARACTER = "scout-id"


def fixture():
    legacy = engine.migrate(engine.DEFAULT)
    legacy["ally"] = engine.imported_friend()
    enemy = engine.gen_enemy(21, "Обычный", False)
    enemy.update(id=1, name="Страж", level=21, hp=800, hp_max=800, armor=0, initiative=1)
    legacy["enemies"] = [enemy]
    state = engine.migrate_save(legacy)
    scout = engine.imported_friend()
    scout.update(name="Следопыт", initiative=99, mana_current=30, mana_max=30)
    scout["sheet_profile"]["equipment"] = []
    scout["actions"] = [engine.action_template("Удар", amount=1000, reach="Любая",
                                               mana_cost=10, cooldown=2)]
    register_character(state, CHARACTER, scout, combat_token=TOKEN,
                       controller_role="player", controller_id="second-player")
    return state, scout


class UniversalPartyTests(TestCase):
    def test_registration_and_controller_independence(self):
        state, source = fixture()
        original = deepcopy(state)
        for key, token in ((CHARACTER, "character:other"), ("other-id", TOKEN)):
            with self.assertRaises(ValueError):
                register_character(state, key, source, combat_token=token, controller_role="gm")
            self.assertEqual(state, original)
        actors = list_characters(state)
        self.assertEqual(len(actors), 3)
        self.assertEqual({row.combat_token for row in actors}, {"player", "ally", TOKEN})
        scout = get_mutable_character(state, CHARACTER, state_campaign_id=None, active_campaign_id=None)
        self.assertIs(scout, engine.participant(state, TOKEN))
        scout["name"] = "Другое имя"
        self.assertEqual(source["name"], "Следопыт")
        assign_controller(state, CHARACTER, "gm", "table-gm")
        self.assertEqual(character_controller(state, CHARACTER), {"role": "gm", "id": "table-gm"})
        self.assertEqual(character_controller(state, COMPANION_ID), {"role": "player", "id": "player"})
        self.assertEqual(state["battle"]["character_tokens"][TOKEN], CHARACTER)
        self.assertEqual(engine.migrate_save(state), state)

    def test_local_player_battle_selector_uses_assigned_token(self):
        from shutil import copyfile

        from streamlit.testing.v1 import AppTest

        state, _ = fixture()
        assign_controller(state, CHARACTER, "player")
        engine.set_initiative(state, TOKEN, 999)
        engine.start_combat(state)
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            script = root / "kalista_app.py"
            copyfile(Path(__file__).with_name(script.name), script)
            path = root / "kalista_save.json"
            write_state(path, state, revision(""), engine.migrate_save)
            app = AppTest.from_file(str(script), default_timeout=20)
            app.secrets["access"] = {"gm_password": "g", "player_password": "p"}
            app.session_state["_identity"] = Identity("player", "player")
            app.session_state["player_section"] = "Бой"
            app.run()
            self.assertFalse(list(app.exception))
            app.selectbox(key="player_controlled_token").set_value(TOKEN).run()
            self.assertFalse(list(app.exception))
            self.assertFalse(next(button for button in app.button if button.label == "Конец моего хода").disabled)
            next(button for button in app.button if button.label == "Конец моего хода").click().run()
            self.assertFalse(list(app.exception))
            current, _ = load_current_state(path)
            self.assertNotEqual(engine.actor_token(engine.get_current_actor(current)), TOKEN)

    def test_joint_battle_restore_and_rewards(self):
        state, _ = fixture()
        state["distance_mode"] = "meters"
        state["loot_settings"] = settings(state)
        state["loot_settings"]["chances"]["Обычный"] = 100
        ensure_positions(state)
        engine.set_initiative(state, TOKEN, 999)
        engine.start_combat(state)
        self.assertEqual(engine.actor_token(engine.get_current_actor(state)), TOKEN)
        self.assertTrue({"player", "ally", TOKEN} <= {engine.actor_token(row) for row in state["turn_order"]})
        self.assertEqual(len({tuple(point) for point in state["positions"].values()}), 4)
        scout = engine.participant(state, TOKEN)
        engine.add_effect(scout, dict(kind="shield", name="Щит", value=10, duration=2), state["round"])
        action = scout["actions"][0]["id"]
        starting_mana = engine.participant(state, "player")["mana_current"]
        with TemporaryDirectory() as temporary:
            path = Path(temporary) / "save.json"
            write_state(path, state, revision(""), engine.migrate_save)
            snapshot = create_snapshot(path)
            cold, _ = load_current_state(path)
            self.assertEqual(cold, state)
            with self.assertRaisesRegex(ValueError, "контроллеру"):
                apply_player_action(path, cold, action, ["enemy:1"], token=TOKEN)
            with patch.object(engine.random, "random", return_value=.99):
                acted, _, _ = apply_player_action(path, cold, action, ["enemy:1"], token=TOKEN,
                                                   controller_id="second-player")
            updated = engine.participant(acted, TOKEN)
            self.assertEqual(updated["mana_current"], 20)
            self.assertEqual(updated["actions"][0]["cooldown_left"], 2)
            self.assertTrue(updated["effects"])
            self.assertFalse(engine.participant(acted, "ally").get("effects"))
            self.assertEqual(engine.participant(acted, "player")["mana_current"], starting_mana)
            progressed, rev = finish_player_turn(path, acted, token=TOKEN, controller_id="second-player")
            self.assertNotEqual(engine.actor_token(engine.get_current_actor(progressed)), TOKEN)
            for _ in progressed["turn_order"]:
                if engine.actor_token(engine.get_current_actor(progressed)) == TOKEN:
                    break
                engine.advance_turn(progressed)
            self.assertEqual(engine.actor_token(engine.get_current_actor(progressed)), TOKEN)
            self.assertEqual(engine.participant(progressed, TOKEN)["actions"][0]["cooldown_left"], 1)
            engine.end_combat(progressed)
            self.assertEqual({row["token"] for row in progressed["last_battle_reward"]["heroes"]},
                             {"player", "ally", TOKEN})
            batch = progressed["loot_batches"][-1]
            found = batch["items"][0]
            legendary = dict(found["item"], type="Оружие", rarity="Легендарный", qty=1,
                             use=None, gear=dict(slot="Оружие 1", ally_bonuses={"Атака": 10},
                                                 root_bonuses={"attack": 10}))
            assign_loot(progressed, found["id"], TOKEN, legendary)
            gear = engine.participant(progressed, TOKEN)["sheet_profile"]["equipment"][0]
            self.assertEqual(gear["growth"]["owner"], f"character:{CHARACTER}")
            self.assertEqual(progressed["loot_batches"][-1]["items"][0]["recipient"], TOKEN)
            rev = write_state(path, progressed, rev, engine.migrate_save)
            self.assertEqual(load_current_state(path)[0], progressed)
            restored = restore_snapshot(path, snapshot, rev, engine.migrate_save)
            self.assertEqual(restored, cold)
            self.assertTrue(restored["combat_active"])


if __name__ == "__main__":
    main()
