from kalista_auth import Identity
import json
from copy import deepcopy
from pathlib import Path
from shutil import copyfile
from tempfile import TemporaryDirectory
from unittest import TestCase, main
from unittest.mock import patch

from streamlit.runtime.memory_media_file_storage import MemoryMediaFileStorage
from streamlit.testing.v1 import AppTest

import kalista_engine as engine
from kalista_character_fields import KALISTA_ROOT_FIELDS
from kalista_compare import totals
from kalista_characters import REGISTRY_FIELD
from kalista_storage import load_current_state, migration_backup_path, read_state
from проверка_боевых_циклов_калисты import fixture


class KalistaInterfaceTests(TestCase):
    def rerun(self, app):
        app.run()
        self.assertFalse(list(app.exception))

    def click(self, app, key):
        app.button(key=key).click()
        self.rerun(app)

    def snapshot(self, state):
        keys = KALISTA_ROOT_FIELDS["character"]
        caster = engine.participant(state, "player")
        personal = {key: value for key, value in caster.items() if key in keys}
        campaign = {key: value for key, value in state.items()
                    if key not in keys | {REGISTRY_FIELD, "test_kalista", "battle_rewards",
                                          "last_battle_reward", "loot_batches", "combat_log"}}
        # Battle IDs are generated per run. Compare the payloads independently.
        rewards = {key: value for key, value in state["battle_rewards"].items() if key != "id"}
        last = {key: value for key, value in state["last_battle_reward"].items() if key != "battle_id"}
        loot = [batch["items"] for batch in state["loot_batches"]]
        log = [entry.split("] ", 1)[-1] for entry in state["combat_log"]]
        return deepcopy((personal, campaign, rewards, last, loot, log))

    def test_ui_and_battle_lifecycle_with_both_character_locations(self):
        source = fixture()
        source.update(pepel=5, crit_chance=0, crit_boost_active=False)
        source["hp_current"] = 119
        source["mana_current"] = 1200
        source["loot_settings"] = {
            "chances": {"Обычный": 0, "Элитный": 0, "Босс": 0},
            "weights": {key: [1, 0, 0, 0, 0] for key in ("Обычный", "Элитный", "Босс")},
        }
        spell = source["spells"][0]
        spell.update(reach="Любая", area_shape="circle", area_radius_m=0, cd_left=0)
        slot = "Оружие 1 (посох)"
        source.setdefault("equipment_reserve", []).append(dict(deepcopy(source["equipment"][slot]),
                                                 id="integration-gear", slot=slot, name="Проверочный посох"))
        area = source["spells"][1]
        area.update(reach="Любая", area_shape="circle", area_radius_m=1, cd_left=0)
        source["enemies"][0]["hp"] = 1
        source["enemies"].append(dict(deepcopy(source["enemies"][0]), id=2, name="Вторая цель"))
        item = dict(id="integration-loot", name="Проверочная добыча", rarity="Обычный",
                    type="Прочее", qty=1, desc="", use=None, gear=None)
        source["loot_batches"] = [dict(battle_id="fixture", items=[
            dict(id=item["id"], enemy="Источник", item=item, recipient="", discarded=False),
        ])]
        source["distance_mode"] = "meters"
        source["positions"].update(player=[0, 0], ally=[5, 0], **{"enemy:1": [4, 0], "enemy:2": [12, 0]})
        results = []
        for detached in (False, True):
            with self.subTest(native=detached):
                state = engine.migrate_save(source) if detached else deepcopy(source)
                before = deepcopy(state)
                engine.participant(state, "player")["pepel"] = 4
                rejected = deepcopy(state)
                with self.assertRaisesRegex(ValueError, "5 Пепла"):
                    engine.activate_pepel(state)
                self.assertEqual(state, rejected)
                engine.participant(state, "player")["pepel"] = 5
                self.assertEqual(state, before)
                with TemporaryDirectory() as temporary:
                    root = Path(temporary)
                    script = root / "kalista_app.py"
                    copyfile(Path(__file__).with_name(script.name), script)
                    save = root / "kalista_save.json"
                    save.write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")
                    original = save.read_bytes()
                    app = AppTest.from_file(str(script), default_timeout=15)
                    app.secrets["access"] = {"gm_password": "g", "player_password": "p"}
                    app.session_state["_identity"] = Identity("gm", "gm")
                    app.session_state["_edit_mode"] = True
                    self.rerun(app)
                    saved, _ = read_state(save)
                    self.assertEqual(saved["schema_version"], 34)
                    if detached:
                        self.assertFalse(migration_backup_path(save).exists())
                    else:
                        self.assertEqual(migration_backup_path(save).read_bytes(), original)
                    self.assertTrue(any("Калиста Клиф" in item.value for item in app.markdown))
                    self.assertTrue(any("HP 119/" in item.proto.text for item in app.get("progress")))
                    visible = engine.public_player_state(app.session_state["data"])
                    self.assertEqual((visible["hero"]["name"], visible["hero"]["hp_current"]),
                                     ("Калиста Клиф", 119))
                    self.assertEqual(totals(app.session_state["data"], "player")["Броня"], source["armor"])

                    for page in ("Экипировка", "Характеристики", "Инвентарь", "Заклинания", "Квесты"):
                        app.radio(key="page").set_value(page)
                        self.rerun(app)
                    app.radio(key="page").set_value("Экипировка")
                    self.rerun(app)
                    equip = next(button for button in app.button if str(button.key).startswith("edit_root_equip_"))
                    self.click(app, equip.key)
                    app.radio(key="page").set_value("Заклинания")
                    self.rerun(app)
                    self.click(app, f"skill_buy_player_spell:{spell['id']}")
                    self.assertEqual(engine.participant(app.session_state["data"], "player")["skill_points"],
                                     source["skill_points"] - 1)
                    app.radio(key="page").set_value("Квесты")
                    self.rerun(app)
                    app.text_area(key="quest_personal_notes").set_value("Заметка из интерфейса")
                    next(button for button in app.button if button.label == "Сохранить заметки").click()
                    self.rerun(app)
                    self.assertEqual(engine.participant(app.session_state["data"], "player")["notes"],
                                     "Заметка из интерфейса")
                    app.toggle(key="_edit_mode").set_value(False)
                    self.rerun(app)
                    for page in ("Квесты", "Экипировка", "Характеристики", "Инвентарь", "Заклинания"):
                        app.radio(key="page").set_value(page)
                        self.rerun(app)

                    app.radio(key="page").set_value("Бой")
                    self.rerun(app)
                    self.click(app, "pep_act")
                    caster = engine.participant(app.session_state["data"], "player")
                    self.assertTrue(caster["pepel_empower"])
                    self.assertEqual(caster["pepel"], 0)
                    self.assertTrue(app.button(key="pep_act").disabled)
                    mana = caster["mana_current"]
                    regen = caster["mana_regen"]
                    self.click(app, "battle_short_rest")
                    caster = engine.participant(app.session_state["data"], "player")
                    self.assertEqual(caster["mana_current"], min(caster["mana_max"], mana + regen * 3))

                    self.click(app, "battle_start")
                    self.assertTrue(app.session_state["data"]["combat_active"])
                    self.click(app, f"cast_{spell['id']}")
                    current = app.session_state["data"]
                    self.assertEqual(engine.participant(current, "enemy:1")["hp"], 0)
                    initial_round = current["round"]
                    for _ in range(len(current["turn_order"])):
                        self.click(app, "battle_next")
                        if app.session_state["data"]["round"] > initial_round:
                            break
                    self.assertGreater(app.session_state["data"]["round"], initial_round)
                    app.selectbox(key="battle_spell").set_value(area["id"])
                    app.selectbox(key="turn_target_player").set_value("enemy:2")
                    self.rerun(app)
                    self.click(app, f"cast_area_{area['id']}")
                    self.assertEqual(engine.participant(app.session_state["data"], "enemy:2")["hp"], 0)
                    self.click(app, "battle_finish_visible")
                    self.assertFalse(app.session_state["data"]["combat_active"])
                    self.click(app, "loot_integration-loot_assign")
                    self.click(app, "battle_long_rest")

                    saved, _ = read_state(save)
                    restored = engine.participant(saved, "player")
                    self.assertEqual(restored["hp_current"], restored["hp_max"])
                    self.assertEqual(restored["mana_current"], restored["mana_max"])
                    self.assertEqual(restored["effects"], [])
                    self.assertFalse(restored["pepel_empower"])
                    self.assertTrue(all(item["cd_left"] == 0 for item in restored["spells"]))
                    self.assertEqual(restored["xp"], source["xp"] + 192)
                    self.assertTrue(any(row["name"] == item["name"] for row in restored["inventory"]))
                    self.assertEqual(saved["positions"], {key: source["positions"][key] for key in ("player", "ally")})
                    self.assertFalse(saved.keys() & KALISTA_ROOT_FIELDS["character"])
                    restarted = AppTest.from_file(str(script), default_timeout=15)
                    restarted.secrets["access"] = app.secrets["access"]
                    restarted.session_state["_identity"] = Identity("gm", "gm")
                    restarted.session_state["_edit_mode"] = True
                    raw = save.read_bytes()
                    media = MemoryMediaFileStorage("/mock/media")
                    with patch("streamlit.testing.v1.app_test.MemoryMediaFileStorage", return_value=media):
                        self.rerun(restarted)
                    export = next(button for button in restarted.get("download_button")
                                  if "Экспорт сохранения" in button.proto.label)
                    exported = root / "export.json"
                    exported.write_bytes(media.get_file(export.proto.url.rsplit("/", 1)[-1]).content)
                    self.assertEqual(load_current_state(exported)[0], saved)
                    self.assertFalse(migration_backup_path(exported).exists())
                    self.assertEqual(restarted.session_state["data"], saved)
                    self.assertEqual(save.read_bytes(), raw)
                    results.append(self.snapshot(saved))
        self.assertEqual(results[:1], results[1:])


if __name__ == "__main__":
    main()
