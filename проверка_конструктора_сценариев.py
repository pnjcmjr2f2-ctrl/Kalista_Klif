import json
from pathlib import Path
from shutil import copyfile
from tempfile import TemporaryDirectory
from unittest import TestCase, main
from unittest.mock import patch

from streamlit.runtime.memory_media_file_storage import MemoryMediaFileStorage
from streamlit.testing.v1 import AppTest

import kalista_engine as e
from kalista_campaigns import CampaignSelection, create_campaign
from kalista_map_background import ROOT, catalog
from kalista_storage import create_snapshot, load_current_state, restore_snapshot, revision, write_state
from проверка_сценариев import GM, PLAYER, campaign


class ScenarioUI(TestCase):
    def run_app(self, app):
        app.run()
        self.assertFalse(list(app.exception), list(app.exception))
        return app

    def button(self, app, label):
        item = next(button for button in app.button if button.label == label)
        self.assertFalse(item.disabled, label)
        item.click()
        self.run_app(app)

    def widget(self, app, kind, label):
        return next(item for item in getattr(app, kind) if item.label == label)

    def choose(self, app, label, value, *, redraw=True):
        self.widget(app, "selectbox", label).set_value(value)
        if redraw:
            self.run_app(app)

    def section(self, app, section):
        self.widget(app, "radio", "Раздел сценария").set_value(section)
        self.run_app(app)

    def prepare(self, root):
        script = root / "kalista_app.py"
        copyfile(Path(__file__).with_name(script.name), script)
        save = root / "kalista_save.json"
        data = campaign()
        e.set_initiative(data, "player", 998)
        caster = e.participant(data, "player")
        caster["mana_current"] = caster["mana_max"]
        spell = caster["spells"][0]
        spell.update(reach="Любая", area_radius_m=0, cd_left=0)
        write_state(save, data, revision(""), e.migrate_save)
        return script, save, spell["id"]

    def client(self, script, identity=GM):
        app = AppTest.from_file(str(script), default_timeout=25)
        app.secrets["access"] = {"gm_password": "g", "player_password": "p"}
        app.session_state["_identity"] = identity
        if identity == GM:
            app.session_state["page"] = "Сценарий"
            app.session_state["_edit_mode"] = True
        else:
            app.session_state["page"] = "Сценарий"
            app.session_state["player_section"] = "Сцена"
        return self.run_app(app)

    def draft(self, app):
        return app.session_state["_scenario_drafts"][None]["definition"]

    def test_create_play_export_reuse_and_restore(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            script, save, spell_id = self.prepare(root)
            gm = self.client(script)
            self.widget(gm, "text_input", "Название сценария").set_value("Свет маяка")
            self.widget(gm, "text_area", "Закрытые заметки сценария").set_value("PRIVATE_PLAN")
            self.button(gm, "Создать черновик")
            self.section(gm, "Сцены")
            for name, summary in (("Причал", "Сигнальная лодка"), ("Маяк", "Враг у маяка"),
                                  ("Берег", "FUTURE_EPILOGUE")):
                self.widget(gm, "text_input", "Название сцены").set_value(name)
                self.widget(gm, "text_area", "Открытое описание").set_value(summary)
                self.button(gm, "Сохранить сцену")
            gate, fight, end = self.draft(gm)["scenes"]
            self.section(gm, "NPC")
            self.widget(gm, "text_input", "Имя NPC").set_value("Лоцман")
            self.widget(gm, "text_area", "Открытое описание NPC").set_value("Знает берег")
            self.widget(gm, "text_area", "Закрытые заметки NPC").set_value("PRIVATE_NPC")
            self.button(gm, "Сохранить NPC")
            npc = next(iter(self.draft(gm)["npcs"]))
            self.section(gm, "Противники")
            self.widget(gm, "text_input", "Имя противника").set_value("Страж")
            self.widget(gm, "number_input", "HP противника").set_value(5)
            self.widget(gm, "text_area", "Описание противника").set_value("PRIVATE_FOE")
            self.button(gm, "Сохранить шаблон")
            template = next(iter(self.draft(gm)["enemies"]))
            self.choose(gm, "Шаблон противника", template)
            self.widget(gm, "text_input", "Название способности").set_value("Удар стража")
            self.widget(gm, "number_input", "Базовая величина").set_value(2)
            self.button(gm, "Сохранить способность")
            self.section(gm, "Карты")
            asset = next(row["id"] for row in catalog() if (ROOT / row["file"]).is_file())
            self.choose(gm, "Карта из библиотеки", asset)
            self.button(gm, "Сохранить параметры карты")
            self.section(gm, "Квесты и награды")
            self.widget(gm, "text_input", "Название квеста").set_value("Подать сигнал")
            self.button(gm, "Сохранить квест")
            quest = next(iter(self.draft(gm)["quests"]))
            self.widget(gm, "text_input", "Название квеста").set_value("PRIVATE_QUEST")
            self.widget(gm, "checkbox", "Виден игрокам в связанной сцене").set_value(False)
            self.button(gm, "Сохранить квест")
            hidden = next(key for key in self.draft(gm)["quests"] if key != quest)
            self.choose(gm, "Сцена для награды", fight)
            self.widget(gm, "text_input", "Название награды").set_value("Ключ маяка")
            self.button(gm, "Сохранить награду")
            self.section(gm, "Сцены")
            self.choose(gm, "Сцена", gate)
            self.widget(gm, "multiselect", "NPC сцены").set_value([npc])
            self.widget(gm, "multiselect", "Квесты сцены").set_value([quest, hidden])
            self.button(gm, "Сохранить сцену")
            self.choose(gm, "Сцена", fight)
            self.choose(gm, "Карта сцены", asset, redraw=False)
            self.button(gm, "Сохранить сцену")
            self.widget(gm, "number_input", "Страж").set_value(2)
            self.button(gm, "Сохранить состав столкновения")
            self.section(gm, "Карты")
            self.choose(gm, "Сцена для расстановки", fight)
            self.choose(gm, "Фигурка", "character:scout")
            self.widget(gm, "number_input", "X, м").set_value(10.)
            self.button(gm, "Сохранить координаты")
            self.assertEqual(self.draft(gm)["scenes"][fight]["positions"]["character:scout"], [10., 0.])

            self.section(gm, "Переходы")
            self.choose(gm, "Исходная сцена", gate)
            self.choose(gm, "Целевая сцена", fight)
            self.choose(gm, "Условие квеста", quest, redraw=False)
            self.button(gm, "Сохранить переход")
            self.choose(gm, "Исходная сцена", fight)
            self.choose(gm, "Целевая сцена", end)
            self.widget(gm, "checkbox", "Требуется победа").set_value(True)
            self.button(gm, "Сохранить переход")
            self.section(gm, "Общие сведения")
            self.choose(gm, "Начальная сцена", gate, redraw=False)
            self.button(gm, "Назначить начальную сцену")

            other_write, current = load_current_state(save)
            other_write["gm_notes"] = "Параллельная правка"
            write_state(save, other_write, current, e.migrate_save)
            before = save.read_bytes()
            self.widget(gm, "checkbox", "Подтверждаю публикацию сценария").set_value(True)
            self.run_app(gm)
            self.button(gm, "Начать прохождение")
            self.assertTrue(list(gm.error))
            self.assertEqual(save.read_bytes(), before)
            self.button(gm, "Обновить игру")
            self.button(gm, "Обновить ревизию черновика")
            self.widget(gm, "checkbox", "Подтверждаю публикацию сценария").set_value(True)
            self.run_app(gm)
            self.button(gm, "Начать прохождение")
            snapshot = create_snapshot(save)

            player = self.client(script, PLAYER)
            self.run_app(player)
            text = "\n".join(element.value for element in player.markdown)
            self.assertIn("Сигнальная лодка", text)
            self.assertIn("Лоцман", text)
            self.assertIn("Подать сигнал", text)
            self.assertNotIn("FUTURE_EPILOGUE", text)
            self.assertNotIn("PRIVATE", text)
            self.assertFalse(any(button.label == "Начать прохождение" for button in player.button))

            self.section(gm, "Прохождение")
            self.assertTrue(any("должен иметь статус" in row.value for row in gm.caption))
            self.choose(gm, "Статус квеста", "Выполнен", redraw=False)
            self.button(gm, "Обновить статус квеста")
            self.button(gm, "Перейти · Маяк")
            self.button(gm, "Запустить столкновение")
            gm.radio(key="page").set_value("Бой")
            self.run_app(gm)
            current = gm.session_state["data"]
            enemy_ids = current["scenario_progress"]["encounter"]["enemy_ids"]
            scout = e.participant(current, "character:scout")
            self.choose(gm, "Цель действия", f"enemy:{enemy_ids[0]}")
            with patch.object(e.random, "random", return_value=.99):
                gm.button(key=f"perform_character:scout_{scout['actions'][0]['id']}").click()
                self.run_app(gm)
                gm.button(key="battle_next").click()
                self.run_app(gm)
                gm.selectbox(key="battle_spell").set_value(spell_id)
                gm.selectbox(key="turn_target_player").set_value(f"enemy:{enemy_ids[1]}")
                self.run_app(gm)
                gm.button(key=f"cast_{spell_id}").click()
                self.run_app(gm)
            self.assertTrue(all(e.participant(gm.session_state["data"], f"enemy:{ident}")["hp"] == 0
                                for ident in enemy_ids))
            gm.button(key="battle_finish_visible").click()
            self.run_app(gm)
            gm.radio(key="page").set_value("Сценарий")
            self.run_app(gm)
            self.section(gm, "Прохождение")
            self.button(gm, "Выдать предмет")
            self.button(gm, "Перейти · Берег")
            self.widget(gm, "checkbox", "Подтверждаю завершение приключения").set_value(True)
            self.run_app(gm)
            self.button(gm, "Завершить приключение")

            cold = self.client(script)
            self.section(cold, "Прохождение")
            self.assertTrue(any("Сценарий завершён" in row.value for row in cold.success))
            completed, rev = load_current_state(save)
            self.assertEqual(completed["schema_version"], 34)
            self.assertEqual(completed["scenario_progress"]["completed"], [gate, fight, end])
            self.assertEqual({row["token"] for row in completed["last_battle_reward"]["heroes"]},
                             {"character:scout", "player"})
            self.assertEqual([item["recipient"] for batch in completed["loot_batches"] for item in batch["items"]],
                             ["player"])

            cold.radio(key="scenario:None:section").set_value("Общие сведения")
            media = MemoryMediaFileStorage("/mock/media")
            with patch("streamlit.testing.v1.app_test.MemoryMediaFileStorage", return_value=media):
                self.run_app(cold)
            download = next(item for item in cold.get("download_button")
                            if item.proto.label == "Экспорт описания приключения")
            exported = media.get_file(download.proto.url.rsplit("/", 1)[-1]).content
            self.assertEqual(json.loads(exported), completed["scenario"])

            restored = restore_snapshot(save, snapshot, rev, e.migrate_save)
            self.assertEqual(restored["active_scene_id"], gate)
            self.assertFalse(restored["scenario_progress"]["finished"])
            second = create_campaign(root / "campaigns", e.migrate_save(e.DEFAULT))
            selection = CampaignSelection(save, root / "campaigns")
            selection.switch(selection.read(), second)
            importer = self.client(script)
            upload = self.widget(importer, "file_uploader", "Импорт описания приключения")
            upload.upload("scenario.json", exported)
            self.run_app(importer)
            self.button(importer, "Загрузить в черновик")
            self.section(importer, "Карты")
            self.choose(importer, "Сцена для расстановки", fight)
            self.button(importer, "Убрать позиции отсутствующих персонажей")
            self.section(importer, "Общие сведения")
            self.widget(importer, "checkbox", "Подтверждаю публикацию сценария").set_value(True)
            self.run_app(importer)
            self.button(importer, "Начать прохождение")
            independent, _ = load_current_state(selection.save_path(second))
            self.assertEqual(independent["scenario"]["id"], completed["scenario"]["id"])
            self.assertEqual(independent["scenario_progress"]["visited"], [gate])
            self.assertFalse(independent["scenario_progress"]["finished"])
            self.assertEqual(load_current_state(save)[0], restored)


    def test_drafts_stay_with_their_campaign(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            script, save, _ = self.prepare(root)
            campaigns = root / "campaigns"
            second = create_campaign(campaigns, campaign())
            selection = CampaignSelection(save, campaigns)
            gm = self.client(script)
            self.widget(gm, "text_input", "Название сценария").set_value("Черновик причала")
            self.button(gm, "Создать черновик")
            selection.switch(selection.read(), second)
            self.run_app(gm)
            gm.radio(key="page").set_value("Сценарий")
            self.run_app(gm)
            self.widget(gm, "text_input", "Название сценария").set_value("Черновик леса")
            self.button(gm, "Создать черновик")
            selection.switch(selection.read(), None)
            self.run_app(gm)
            gm.radio(key="page").set_value("Сценарий")
            self.run_app(gm)
            self.assertEqual(self.widget(gm, "text_input", "Название сценария").value, "Черновик причала")
            self.assertEqual(gm.session_state["_scenario_drafts"][second]["definition"]["name"], "Черновик леса")
            self.assertNotIn("scenario", load_current_state(save)[0])
            self.assertNotIn("scenario", load_current_state(selection.save_path(second))[0])


if __name__ == "__main__":
    main()
