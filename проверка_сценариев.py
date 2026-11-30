import json
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, main
from unittest.mock import patch

import kalista_engine as e
import kalista_scenarios as s
from kalista_auth import Identity
from kalista_campaigns import campaign_save_path, create_campaign
from kalista_characters import register_character
from kalista_loot import assign_loot, settings
from kalista_map_background import catalog, map_id
from kalista_player_model import create_character_sheet
from kalista_storage import (
    StaleState, create_snapshot, load_current_state, restore_snapshot, revision, write_state,
)

GM = Identity("gm", "gm")
PLAYER = Identity("player", "player")


def adventure():
    draft = s.new_scenario(GM, "Сигнал башни", "Найти пропавший дозор.", gm_notes="PRIVATE_PLAN")
    s.put_npc(draft, GM, "keeper", "Смотритель", role="Проводник", biography="PRIVATE_BIO",
              description="Ждёт у ворот.", gm_notes="PRIVATE_NPC")
    s.put_quest(draft, GM, "signal", "Подать сигнал", "Зажечь фонарь.")
    enemy = e.gen_enemy(3, "Обычный", False)
    enemy.update(name="Страж", level=3, hp=16, hp_max=16, armor=0, initiative=1,
                 description="PRIVATE_ENEMY", actions=[e.action_template("Удар", amount=3)],
                 equipment=[{"name": "PRIVATE_GEAR"}])
    s.put_enemy(draft, GM, "guard", enemy)
    location = catalog()[0]["id"]
    s.put_map(draft, GM, location, [0, 0], [100, 0], 5,
              walls=[dict(id="wall", first=[-10, -10], second=[-5, -10],
                          movement=True, attacks=True)])
    first = s.create_scene(draft, GM, "Ворота", scene_id="gate", summary="Открытая сцена",
                           gm_notes="PRIVATE_SCENE", npc_ids=["keeper"], quest_ids=["signal"])
    reward = dict(name="Ключ башни", type="Прочее", qty=1, rarity="Обычный", desc="", use=None)
    fight = s.create_scene(draft, GM, "Дозор", scene_id="fight", map_id=location,
                           positions={"character:scout": [0, 0]}, npc_ids=["keeper"],
                           opponents=[dict(template="guard", position=[2, 0]),
                                      dict(template="guard", position=[4, 0])], rewards=[reward])
    final = s.create_scene(draft, GM, "FUTURE_SCENE", scene_id="end")
    s.update_scene(draft, GM, first, transitions=[{"to": fight, "quest": "signal", "status": "Выполнен"}])
    s.update_scene(draft, GM, fight, transitions=[{"to": final, "victory": True}])
    s.set_initial_scene(draft, GM, first)
    return draft


def campaign():
    data = e.migrate_save(e.DEFAULT)
    attack = e.action_template("Выстрел", amount=30, reach="Любая")
    scout = create_character_sheet("Дозорный", level=3, actions=[attack])
    register_character(data, "scout", scout, combat_token="character:scout", controller_role="gm")
    e.set_initiative(data, "character:scout", 999)
    data["loot_settings"] = settings(data)
    data["loot_settings"]["chances"] = dict.fromkeys(data["loot_settings"]["chances"], 0)
    return data


class ScenarioTests(TestCase):
    def test_complete_adventure_with_independent_enemies_and_frozen_reward(self):
        draft = adventure()
        data = campaign()
        s.install_scenario(data, GM, draft)
        import kalista_item_loot as loot
        import kalista_items as items

        template = items.put_template(data, GM, dict(
            name="Осколок", description="", category="Сюжетный предмет", slot="", rarity="Обычный",
            bonuses={}, price=0, min_level=1, stackable=True, abilities=[], resources=[],
            use_ability=None, charges=0, scaling={}))
        table = loot.put_table(data, GM, dict(name="Сценарная добыча", rolls=1, empty_weight=1, entries=[
            dict(item=template, minimum=1, maximum=1, weight=0, guaranteed=True)]))
        for kind, target in (("templates", "guard"), ("scenes", "fight")):
            loot.bind_table(data, GM, kind, loot.scene_key(draft["id"], target), table)
        self.assertEqual(s.available_transitions(data, GM), [])
        s.set_quest_status(data, GM, "signal", "Выполнен")
        self.assertEqual(s.available_transitions(data, GM), ["fight"])
        s.transition(data, GM, "fight")
        self.assertEqual(map_id(data), draft["scenes"]["fight"]["map_id"])
        s.start_encounter(data, GM)
        self.assertEqual(e.actor_token(e.get_current_actor(data)), "character:scout")
        first, second = [f"enemy:{row['id']}" for row in data["enemies"]]
        self.assertNotEqual(first, second)
        self.assertEqual(data["positions"][second], [4, 0])
        npc = s.add_scene_npc(data, GM, "keeper", position=[0, 2])
        self.assertEqual(e.participant(data, npc)["source_npc_id"], "keeper")
        self.assertNotIn("PRIVATE", json.dumps(e.public_player_state(data), ensure_ascii=False))
        with self.assertRaises(ValueError):
            s.transition(data, GM, "end")
        with self.assertRaises(ValueError):
            e.activate_scene(data, "end")
        original = deepcopy(data["enemies"])
        s.update_scene(draft, GM, "fight", rewards=[])
        new_guard = dict(draft["enemies"]["guard"], hp=20, hp_max=20)
        s.put_enemy(draft, GM, "guard", new_guard, update=True)
        s.revise_scenario(data, GM, draft)
        self.assertEqual(data["enemies"], original)

        action = e.participant(data, "character:scout")["actions"][0]["id"]
        e.add_effect(e.participant(data, first), dict(kind="shield", name="Щит", value=2, duration=2), 1)
        self.assertFalse(e.participant(data, second)["effects"])
        with patch.object(e.random, "random", return_value=.99):
            e.perform_action(data, "character:scout", action, [first])
            self.assertEqual(e.participant(data, second)["hp"], 16)
            e.perform_action(data, "character:scout", action, [second])
        e.end_combat(data)
        draws = loot.catalog(data)["drafts"]
        self.assertEqual(len(draws), 3)
        self.assertTrue(all(row["rows"] == {template: 1} and row["status"] == "pending" for row in draws.values()))
        self.assertEqual(data["scenario_progress"]["outcomes"], {"fight": "victory"})
        self.assertTrue(any(row["token"] == "character:scout" and row["xp"] > 0
                            for row in data["last_battle_reward"]["heroes"]))
        item = next(reward for batch in data["loot_batches"] for reward in batch["items"])
        self.assertEqual(item["item"]["name"], "Ключ башни")
        assign_loot(data, item["id"], "character:scout")
        e.end_combat(data)
        self.assertEqual(sum(len(batch["items"]) for batch in data["loot_batches"]), 1)
        s.transition(data, GM, "end")
        s.finish_scenario(data, GM)
        self.assertTrue(data["scenario_progress"]["finished"])
        self.assertEqual(e.migrate_save(data), data)

    def test_revision_snapshot_import_and_independent_playthrough(self):
        draft = adventure()
        legacy = campaign()
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            path = root / "kalista_save.json"
            rev = write_state(path, legacy, revision(""), e.migrate_save)
            _, current = s.apply_scenario_operation(path, GM, rev, s.install_scenario, draft)
            scene_snapshot = create_snapshot(path)
            with self.assertRaises(StaleState):
                s.apply_scenario_operation(path, GM, rev, s.set_quest_status, "signal", "Выполнен")
            _, current = s.apply_scenario_operation(path, GM, current, s.set_quest_status, "signal", "Выполнен")
            _, current = s.apply_scenario_operation(path, GM, current, s.transition, "fight")
            _, current = s.apply_scenario_operation(path, GM, current, s.start_encounter)
            cold, _ = load_current_state(path)
            self.assertTrue(cold["combat_active"])
            exported = json.loads(json.dumps(cold, ensure_ascii=False))
            imported_id = create_campaign(root / "campaigns", exported)
            self.assertEqual(load_current_state(campaign_save_path(root / "campaigns", imported_id))[0], cold)
            restored = restore_snapshot(path, scene_snapshot, current, e.migrate_save)
            self.assertEqual(restored["active_scene_id"], "gate")
            self.assertFalse(restored["combat_active"])

            other = deepcopy(legacy)
            s.install_scenario(other, GM, cold["scenario"])
            self.assertEqual(other["scenario"]["id"], cold["scenario"]["id"])
            self.assertEqual(other["scenario_progress"]["visited"], ["gate"])
            self.assertEqual(other["scenario_progress"]["outcomes"], {})
            self.assertEqual(other["scenario_progress"]["quests"]["signal"], "Активен")
            self.assertEqual(e.migrate_save(legacy), legacy)

    def test_existing_streamlit_controls_and_player_visibility(self):
        from shutil import copyfile

        from streamlit.testing.v1 import AppTest

        draft = adventure()
        data = campaign()
        s.install_scenario(data, GM, draft)
        s.set_quest_status(data, GM, "signal", "Выполнен")
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            script = root / "kalista_app.py"
            copyfile(Path(__file__).with_name(script.name), script)
            path = root / "kalista_save.json"
            write_state(path, data, revision(""), e.migrate_save)

            def app(identity):
                instance = AppTest.from_file(str(script), default_timeout=20)
                instance.secrets["access"] = {"gm_password": "g", "player_password": "p"}
                instance.session_state["_identity"] = identity
                return instance

            player = app(PLAYER)
            player.session_state["player_section"] = "Сцена"
            player.run()
            self.assertFalse(list(player.exception))
            public_text = "\n".join(element.value for element in player.markdown)
            self.assertIn("Открытая сцена", public_text)
            self.assertNotIn("PRIVATE", public_text)
            self.assertNotIn("FUTURE_SCENE", public_text)
            gm = app(GM)
            gm.session_state["page"] = "Ведущий"
            gm.session_state["_edit_mode"] = True
            gm.run()
            self.assertFalse(list(gm.exception))
            gm.button(key="scenario_transition:fight").click().run()
            self.assertFalse(list(gm.exception))
            gm.radio(key="page").set_value("Бой").run()
            gm.button(key="battle_start").click().run()
            self.assertFalse(list(gm.exception))
            live, _ = load_current_state(path)
            self.assertTrue(live["combat_active"])
            self.assertEqual(len(live["scenario_progress"]["encounter"]["enemy_ids"]), 2)

    def test_validation_permissions_and_public_projection(self):
        draft = adventure()
        definition = deepcopy(draft)
        for changes in (dict(npc_ids=["missing"]), dict(npc_ids=["keeper", "keeper"]),
                        dict(transitions=[{"to": "missing"}]), dict(transitions=[{"to": "gate"}])):
            with self.assertRaises(ValueError):
                s.update_scene(draft, GM, "gate", **changes)
            self.assertEqual(draft, definition)
        with self.assertRaises(ValueError):
            s.create_scene(draft, GM, "Повтор", scene_id="gate")
        for operation in (lambda: s.list_scenes(draft, PLAYER),
                          lambda: s.update_scene(draft, PLAYER, "gate", name="Обход")):
            with self.assertRaises(ValueError):
                operation()
        self.assertEqual(draft, definition)
        data = campaign()
        existing = deepcopy(data)
        e.create_scene(existing, "Сцена старой кампании")
        original = deepcopy(existing)
        with self.assertRaises(ValueError):
            s.install_scenario(existing, GM, draft)
        self.assertEqual(existing, original)
        s.install_scenario(data, GM, draft)
        untouched = deepcopy(data)
        with self.assertRaises(ValueError):
            s.transition(data, PLAYER, "fight")
        with self.assertRaises(ValueError):
            s.transition(data, GM, "end")
        self.assertEqual(data, untouched)
        public = json.dumps(e.public_player_state(data), ensure_ascii=False)
        self.assertIn("Открытая сцена", public)
        self.assertIn("Смотритель", public)
        self.assertNotIn("PRIVATE", public)
        self.assertNotIn("FUTURE_SCENE", public)
        damaged = deepcopy(data)
        damaged["scenario_progress"]["quests"]["missing"] = "Активен"
        with self.assertRaises(ValueError):
            e.migrate_save(damaged)
        with TemporaryDirectory() as temporary:
            path = Path(temporary) / "save.json"
            rev = write_state(path, data, revision(""), e.migrate_save)
            before = path.read_bytes()
            with self.assertRaises(ValueError):
                s.apply_scenario_operation(path, PLAYER, rev, s.set_quest_status, "signal", "Выполнен")
            self.assertEqual(path.read_bytes(), before)


if __name__ == "__main__":
    main()
