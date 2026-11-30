"""Exercise campaign, account, roster and scenario interfaces in one installation."""
import json
from pathlib import Path
from shutil import copyfile
from tempfile import TemporaryDirectory
from unittest import TestCase, main
from unittest.mock import patch

from streamlit.runtime.memory_media_file_storage import MemoryMediaFileStorage
from streamlit.testing.v1 import AppTest

import kalista_engine as engine
import kalista_scenarios as scenarios
from kalista_auth import Identity
from kalista_campaigns import CampaignSelection, campaign_catalog
from kalista_storage import load_current_state
import проверка_авторизации as auth_checks
import проверка_конструктора_сценариев as scenario_checks


class AtlasIntegration(TestCase):
    run_app = scenario_checks.ScenarioUI.run_app
    button = scenario_checks.ScenarioUI.button
    widget = scenario_checks.ScenarioUI.widget
    choose = scenario_checks.ScenarioUI.choose
    section = scenario_checks.ScenarioUI.section
    login = auth_checks.AuthorizationTests.login

    def page(self, app, page):
        app.radio(key="page").set_value(page)
        self.run_app(app)

    def add_character(self, app, campaign_id, name, controller):
        app.toggle(key="party_create").set_value(True)
        self.run_app(app)
        key = f"_character_creation:{campaign_id}"
        app.text_input(key=key + ":name").set_value(name)
        self.button(app, "Подготовить черновик")
        ident, token, _ = app.session_state[key]
        prefix = f"sheet:{campaign_id}:{ident}:"
        app.selectbox(key=key + ":section").set_value("Заклинания и способности")
        self.run_app(app)
        app.text_input(key=prefix + "ps_action_new_name").set_value("Удар " + name)
        app.number_input(key=prefix + "ps_action_new_amount").set_value(10)
        app.selectbox(key=prefix + "ps_action_new_reach").set_value("Любая")
        self.button(app, "Сохранить способность")
        app.selectbox(key=key + ":controller").set_value(controller)
        self.button(app, "Создать персонажа")
        return token

    def test_new_campaign_with_independent_accounts_and_party(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            script = root / "kalista_app.py"
            copyfile(Path(__file__).with_name(script.name), script)
            selection = CampaignSelection(root / "kalista_save.json", root / "campaigns")
            config = auth_checks.access()

            def client(login, password):
                app = AppTest.from_file(str(script), default_timeout=25)
                app.secrets["access"] = config
                self.run_app(app)
                self.login(app, login, password)
                return app

            gm = client("Ведущий", "gm-test")
            self.page(gm, "Управление кампаниями")
            self.widget(gm, "text_input", "Название кампании").set_value("Северная станция")
            self.button(gm, "Создать кампанию")
            info, = campaign_catalog(selection.root)
            cid = info.campaign_id
            gm.checkbox(key="campaign_management_switch_confirm").set_value(True)
            gm.button(key=f"play_{cid}_{info.version}").click()
            self.run_app(gm)
            self.assertEqual(selection.read().campaign_id, cid)
            save = selection.save_path(cid)
            self.page(gm, "Отряд")
            anna = self.add_character(gm, cid, "Нора", ("player", "anna"))
            boris = self.add_character(gm, cid, "Ивар", ("player", "boris"))
            guide = self.add_character(gm, cid, "Руна", ("gm", "gm"))

            gm.toggle(key="_edit_mode").set_value(True)
            self.page(gm, "Бой")
            gm.radio(key="battle_section").set_value("Очередь")
            self.run_app(gm)
            for token in ("player", "ally"):
                gm.selectbox(key="battle_target").set_value(token)
                self.run_app(gm)
                gm.button(key="queue_exclude").click()
                self.run_app(gm)
            for initiative, token in enumerate((guide, boris, anna), 998):
                gm.selectbox(key="battle_target").set_value(token)
                self.run_app(gm)
                gm.number_input(key="queue_init_" + token).set_value(initiative)
                gm.button(key="queue_apply_init").click()
                self.run_app(gm)
            self.page(gm, "Сценарий")
            before = save.read_bytes()
            upload = self.widget(gm, "file_uploader", "Импорт описания приключения")
            upload.upload("damaged.json", b'{"scenes":')
            self.run_app(gm)
            self.button(gm, "Загрузить в черновик")
            self.assertTrue(any("Импорт отменён" in row.value for row in gm.error))
            self.assertEqual(save.read_bytes(), before)

            identity = Identity("gm", "gm")
            foreign = scenarios.new_scenario(identity, "Чужое приключение")
            first = scenarios.create_scene(foreign, identity, "Чужая сцена")
            scenarios.put_npc(foreign, identity, "foreign-npc", "Чужой проводник",
                              character_id="missing-sheet")
            scenarios.set_initial_scene(foreign, identity, first)
            upload = self.widget(gm, "file_uploader", "Импорт описания приключения")
            upload.upload("foreign.json", json.dumps(foreign).encode())
            self.run_app(gm)
            self.button(gm, "Загрузить в черновик")
            self.widget(gm, "checkbox", "Подтверждаю публикацию сценария").set_value(True)
            self.run_app(gm)
            self.button(gm, "Начать прохождение")
            self.assertTrue(any("Чужой проводник" in row.value and "лист" in row.value for row in gm.error), list(gm.error))
            self.assertEqual(save.read_bytes(), before)
            self.button(gm, "Закрыть черновик")
            self.widget(gm, "text_input", "Название сценария").set_value("Сигнал на перевале")
            self.widget(gm, "text_area", "Закрытые заметки сценария").set_value("GM_ONLY_ATLAS")
            self.button(gm, "Создать черновик")
            self.section(gm, "Сцены")
            for name in ("Депо", "Перевал", "Ущелье", "Долина"):
                self.widget(gm, "text_input", "Название сцены").set_value(name)
                self.widget(gm, "text_area", "Открытое описание").set_value("На месте: " + name)
                self.button(gm, "Сохранить сцену")

            def draft():
                return gm.session_state["_scenario_drafts"][cid]["definition"]

            depot, fight, gorge, final = draft()["scenes"]
            self.section(gm, "NPC")
            self.widget(gm, "text_input", "Имя NPC").set_value("Диспетчер")
            self.widget(gm, "text_area", "Открытое описание NPC").set_value("Ожидает сигнал")
            self.button(gm, "Сохранить NPC")
            npc = next(iter(draft()["npcs"]))
            self.section(gm, "Противники")
            self.widget(gm, "text_input", "Имя противника").set_value("Дозорный")
            self.widget(gm, "number_input", "HP противника").set_value(5)
            self.widget(gm, "number_input", "Мана противника").set_value(73)
            self.widget(gm, "number_input", "Броня").set_value(1)
            self.button(gm, "Сохранить шаблон")
            self.section(gm, "Квесты и награды")
            self.widget(gm, "text_input", "Название квеста").set_value("Восстановить связь")
            self.button(gm, "Сохранить квест")
            quest = next(iter(draft()["quests"]))
            self.choose(gm, "Сцена для награды", gorge)
            self.widget(gm, "text_input", "Название награды").set_value("Жетон станции")
            self.button(gm, "Сохранить награду")
            self.assertEqual([row["name"] for row in draft()["scenes"][gorge]["rewards"]], ["Жетон станции"])
            self.section(gm, "Сцены")
            self.choose(gm, "Сцена", depot)
            self.widget(gm, "multiselect", "NPC сцены").set_value([npc])
            self.widget(gm, "multiselect", "Квесты сцены").set_value([quest])
            self.button(gm, "Сохранить сцену")
            for scene, number in ((fight, 3), (gorge, 1)):
                self.choose(gm, "Сцена", scene)
                self.widget(gm, "number_input", "Дозорный").set_value(number)
                self.button(gm, "Сохранить состав столкновения")
            self.section(gm, "Переходы")
            for source, target in ((depot, fight), (fight, gorge), (gorge, final)):
                self.choose(gm, "Исходная сцена", source)
                self.choose(gm, "Целевая сцена", target)
                if source == depot:
                    self.choose(gm, "Условие квеста", quest, redraw=False)
                else:
                    self.widget(gm, "checkbox", "Требуется победа").set_value(True)
                self.button(gm, "Сохранить переход")
                self.assertEqual([row["to"] for row in draft()["scenes"][source]["transitions"]], [target])
            self.section(gm, "Общие сведения")
            self.choose(gm, "Начальная сцена", depot, redraw=False)
            self.button(gm, "Назначить начальную сцену")
            self.widget(gm, "checkbox", "Подтверждаю публикацию сценария").set_value(True)
            self.run_app(gm)
            self.button(gm, "Начать прохождение")
            a = client("Игрок · anna", "anna-test")
            b = client("Игрок · boris", "boris-test")
            for app in (a, b):
                app.radio(key="player_section").set_value("Сцена")
                self.run_app(app)
                visible = "\n".join(row.value for row in app.markdown)
                self.assertIn("На месте: Депо", visible)
                self.assertIn("Диспетчер", visible)
                self.assertNotIn("GM_ONLY_ATLAS", visible)
                self.assertNotIn("На месте: Долина", visible)

            a.toggle(key="_edit_mode").set_value(True)
            a.radio(key="player_section").set_value("Заметки")
            self.run_app(a)
            self.widget(a, "text_area", "Мои заметки").set_value("Устаревшая правка")
            self.section(gm, "Прохождение")
            self.choose(gm, "Статус квеста", "Выполнен", redraw=False)
            self.button(gm, "Обновить статус квеста")
            before = save.read_bytes()
            self.button(a, "Сохранить заметки")
            self.assertTrue(any("Игра обновилась" in row.value for row in a.error), list(a.error))
            self.assertEqual(save.read_bytes(), before)
            self.button(gm, "Перейти · Перевал")
            self.button(gm, "Запустить столкновение")
            state, _ = load_current_state(save)
            self.assertEqual([engine.actor_token(row) for row in state["turn_order"]
                              if not engine.actor_token(row).startswith("enemy:")], [anna, boris, guide])
            first_enemy = state["scenario_progress"]["encounter"]["enemy_ids"][0]
            self.assertIn(engine.default_opponent(state, f"enemy:{first_enemy}"), {anna, boris, guide})
            for app in (a, b):
                app.radio(key="player_section").set_value("Бой")
                self.run_app(app)
            self.assertNotIn("MP 73/73", str(a))
            self.assertNotIn("итог после защиты", str(a))
            with patch.object(engine.random, "random", return_value=.99):
                enemy_ids = state["scenario_progress"]["encounter"]["enemy_ids"]
                for app, target in zip((a, b), enemy_ids):
                    self.run_app(app)
                    self.choose(app, "Цель действия", f"enemy:{target}")
                    self.button(app, "Применить действие")
                    current, _ = load_current_state(save)
                    self.assertEqual(engine.participant(current, f"enemy:{target}")["hp"], 0,
                                     current["combat_log"][:4])
                    self.button(app, "Конец моего хода")
                self.page(gm, "Бой")
                gm.radio(key="battle_section").set_value("Ход")
                self.run_app(gm)
                current, _ = load_current_state(save)
                self.assertEqual(engine.actor_token(engine.get_current_actor(current)), guide)
                self.button(gm, "Обновить игру")
                self.choose(gm, "Цель действия", f"enemy:{enemy_ids[2]}")
                self.button(gm, "Применить действие")
                current, _ = load_current_state(save)
                self.assertTrue(all(enemy["hp"] == 0 for enemy in current["enemies"]), current["combat_log"][:4])
                gm.button(key="battle_finish_visible").click()
                self.run_app(gm)
                current, _ = load_current_state(save)
                self.assertEqual(current["scenario_progress"]["outcomes"].get(fight), "victory", (
                    [row.value for row in gm.error], current["combat_log"][:4], current["scenario_progress"],
                ))
                self.page(gm, "Сценарий")
                self.section(gm, "Прохождение")
                self.assertIn("Перейти · Ущелье", [row.label for row in gm.button], (
                    [row.value for row in gm.caption], [row.value for row in gm.error],
                ))
                self.button(gm, "Перейти · Ущелье")
                self.button(gm, "Запустить столкновение")
                current, _ = load_current_state(save)
                target, = current["scenario_progress"]["encounter"]["enemy_ids"]
                self.run_app(a)
                self.choose(a, "Цель действия", f"enemy:{target}")
                self.button(a, "Применить действие")
                current, _ = load_current_state(save)
                self.assertEqual(engine.participant(current, f"enemy:{target}")["hp"], 0,
                                 ([row.value for row in a.error], current["combat_log"][:5]))
                self.page(gm, "Бой")
                self.button(gm, "Обновить игру")
                gm.button(key="battle_finish_visible").click()
                self.run_app(gm)
                current, _ = load_current_state(save)
                self.assertEqual(current["scenario_progress"]["outcomes"].get(gorge), "victory",
                                 ([row.value for row in gm.error], current["scenario_progress"]))
            self.page(gm, "Сценарий")
            self.section(gm, "Прохождение")
            reward, = [row for batch in current["loot_batches"] for row in batch["items"]
                       if row["item"]["name"] == "Жетон станции"]
            key = f"loot_{reward['id']}"
            gm.selectbox(key=key + "_recipient").set_value(guide)
            gm.button(key=key + "_assign").click()
            self.run_app(gm)
            self.button(gm, "Перейти · Долина")
            self.widget(gm, "checkbox", "Подтверждаю завершение приключения").set_value(True)
            self.run_app(gm)
            self.button(gm, "Завершить приключение")

            cold = client("Ведущий", "gm-test")
            self.page(cold, "Сценарий")
            self.section(cold, "Прохождение")
            self.assertTrue(any("Сценарий завершён" in row.value for row in cold.success))
            completed, _ = load_current_state(save)
            self.assertEqual(completed["scenario_progress"]["completed"], [depot, fight, gorge, final])
            self.assertEqual(set(completed["scenario_progress"]["outcomes"]), {fight, gorge})
            self.assertEqual({row["token"] for row in completed["last_battle_reward"]["heroes"]}, {anna, boris, guide})
            self.assertIn(("Жетон станции", guide), [
                (row["item"]["name"], row["recipient"]) for batch in completed["loot_batches"]
                for row in batch["items"]
            ])
            self.assertEqual(completed["schema_version"], 34)
            cold.toggle(key="_edit_mode").set_value(True)
            media = MemoryMediaFileStorage("/mock/media")
            with patch("streamlit.testing.v1.app_test.MemoryMediaFileStorage", return_value=media):
                self.run_app(cold)
            download = next(row for row in cold.get("download_button")
                            if row.proto.label == "📥 Экспорт сохранения")
            exported = media.get_file(download.proto.url.rsplit("/", 1)[-1]).content.decode()
            self.assertEqual(json.loads(exported)["scenario_progress"], completed["scenario_progress"])
            for secret in ("gm-test", "old-test", "anna-test", "boris-test",
                           *(entry[key] for entry in config["players"] for key in ("salt", "hash"))):
                self.assertNotIn(secret, exported)



if __name__ == "__main__":
    main()
