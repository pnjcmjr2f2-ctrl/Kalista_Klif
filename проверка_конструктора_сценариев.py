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

    def test_master_panel_end_to_end_and_stale_write(self):
        from uuid import uuid4

        import kalista_abilities as abilities
        import kalista_economy as economy
        import kalista_gm as master
        import kalista_world as world
        from kalista_campaigns import campaign_save_path, create_named_campaign
        from kalista_storage import StaleState, list_snapshots
        from проверка_пользовательских_способностей import definition

        with TemporaryDirectory() as directory:
            root = Path(directory)
            script, legacy, _ = self.prepare(root)
            campaign_id = uuid4().hex
            create_named_campaign(root/"campaigns", campaign_id, "Дозор мастера")
            save = campaign_save_path(root/"campaigns", campaign_id)
            _, rev = load_current_state(save)
            data = campaign()
            abilities.put_ability(data, GM, definition("Ответ восстановления", "reactive", "hp_changed",
                                  [dict(id="shield", kind="shield", value=7)]), ability_id="on_hp")
            abilities.assign_ability(data, GM, "scout", "on_hp")
            data["characters"]["scout"]["actions"][0].update(charges_max=3, charges_left=1, cooldown_left=2)
            faction = economy.configure(data, GM, "factions", {"name": "Дозор"})
            target = "faction:"+faction
            world.set_flag(data, GM, "bridge", False)
            write_state(save, data, rev, e.migrate_save)
            host = self.client(script)
            self.choose(host, "Выбрать кампанию", campaign_id, redraw=False)
            self.widget(host, "checkbox", "Все правки в открытых формах сохранены").check()
            self.button(host, "Переключить кампанию")
            host.radio(key="page").set_value("Панель мастера")
            self.run_app(host)
            self.assertIn("Дозор мастера", [row.value for row in host.subheader])
            self.choose(host, "Раздел панели", "Участники")
            self.choose(host, "Участник панели", "character:scout")
            self.widget(host, "number_input", "Новое значение").set_value(9)
            self.widget(host, "text_input", "Причина корректировки").set_value("PRIVATE_GM: исправление HP")
            self.button(host, "Записать корректировку")
            cold, _ = load_current_state(save)
            scout = cold["characters"]["scout"]
            self.assertEqual(scout["hp"], 9)
            self.assertEqual(scout[abilities.OWNER_STATE]["abilities"]["on_hp"]["uses"]["lifetime"], 0)
            self.choose(host, "Режим работы", "game")
            self.choose(host, "Игровое действие", "heal")
            self.widget(host, "number_input", "Величина действия").set_value(3)
            self.button(host, "Выполнить игровое действие")
            cold, _ = load_current_state(save)
            scout = cold["characters"]["scout"]
            self.assertEqual(scout["hp"], 12)
            self.assertEqual(scout[abilities.OWNER_STATE]["abilities"]["on_hp"]["uses"]["lifetime"], 1)
            self.assertEqual(scout["effects"][0]["value"], 7)
            self.choose(host, "Режим работы", "effects")
            self.widget(host, "text_input", "Причина восстановления").set_value("Исправление зарядов")
            self.button(host, "Применить восстановление")
            cold, _ = load_current_state(save)
            native = cold["characters"]["scout"]["actions"][0]
            self.assertEqual((native["charges_left"], native["cooldown_left"]), (3, 0))
            self.choose(host, "Раздел панели", "Награды")
            self.widget(host, "multiselect", "Получатели награды").set_value(["scout"])
            self.widget(host, "text_input", "Причина выдачи награды").set_value("Дозор завершён")
            self.widget(host, "number_input", "Опыт").set_value(25)
            self.widget(host, "number_input", "Монеты в меди").set_value(15)
            self.widget(host, "multiselect", "Цели репутационной награды").set_value([target])
            self.widget(host, "multiselect", "Изменить флаги мира").set_value(["bridge"])
            self.run_app(host)
            self.widget(host, "number_input", "Изменение · Дозор").set_value(5)
            self.widget(host, "checkbox", "Значение флага").check()
            self.widget(host, "checkbox", "Подтверждаю выдачу награды").check()
            self.run_app(host)
            self.assertIn("Предпросмотр награды", [row.value for row in host.caption])
            self.button(host, "Выдать комплексную награду")
            self.choose(host, "Раздел панели", "Мир")
            self.widget(host, "number_input", "Продвинуть время на минут").set_value(65)
            self.button(host, "Продвинуть игровое время")
            self.choose(host, "Раздел панели", "Журнал ведущего")
            saved, rev = load_current_state(save)
            self.assertEqual([row["type"] for row in saved[master.JOURNAL]],
                             ["Календарь", "Комплексная награда", "Перезарядки и заряды", "Корректировка"])
            self.assertIn("PRIVATE_GM: исправление HP", [row.value for row in host.text])
            self.assertEqual(saved["characters"]["scout"]["sheet_profile"]["xp"], 25)
            self.assertEqual(economy.coins(economy._purse(saved["characters"]["scout"])), 15)
            self.assertEqual(economy.reputation(saved, "scout", target), 5)
            self.assertTrue(world.model(saved)["flags"]["bridge"])
            self.assertEqual(world.model(saved)["time"], 65)
            self.choose(host, "Раздел панели", "Сохранения")
            self.button(host, "Создать снимок")
            snapshot = next(row.name for row in list_snapshots(save) if "_manual_" in row.name)
            self.choose(host, "Раздел панели", "Мир")
            self.widget(host, "number_input", "Продвинуть время на минут").set_value(10)
            self.run_app(host)
            with self.assertRaises(ValueError):
                master.write_operation(save, PLAYER, rev, "world", "time", 1)
            _, current = master.write_operation(save, GM, rev, "world", "time", 20)
            with self.assertRaises(StaleState):
                master.write_operation(save, GM, rev, "world", "time", 10)
            self.run_app(host)
            self.assertTrue(self.widget(host, "button", "Продвинуть игровое время").disabled)
            self.assertEqual(load_current_state(save)[1], current)
            self.choose(host, "Раздел панели", "Сохранения")
            self.choose(host, "Снимок для восстановления", snapshot)
            self.assertTrue(self.widget(host, "button", "Восстановить снимок").disabled)
            self.widget(host, "checkbox", "Подтверждаю замену состояния").check()
            self.run_app(host)
            self.button(host, "Восстановить снимок")
            self.assertEqual(load_current_state(save)[0], saved)
            self.assertNotIn(master.JOURNAL, load_current_state(legacy)[0])
            self.assertNotIn("PRIVATE_GM", str(e.public_player_state(saved)))
            player = self.client(script, PLAYER)
            self.assertFalse(any("Панель мастера" in row.options for row in player.radio))

    def test_world_quest_outcomes_calendar_and_chronicle(self):
        import kalista_economy as eco
        import kalista_items as items
        import kalista_scenarios as scenarios
        import kalista_world as world
        from проверка_исполнения_способностей import item_template

        data = campaign()
        faction = eco.configure(data, GM, "factions", {"name": "Дозор"})
        target = "faction:"+faction
        items.put_template(data, GM, item_template("Фонарь"))
        merchant = eco.configure(data, GM, "merchants", {
            "name": "Лавка", "stock": {}, "restock": {"count": 1, "period": 1}})
        definition = scenarios.new_scenario(GM, "Подъёмный мост")
        start = scenarios.create_scene(definition, GM, "Предместье")
        end = scenarios.create_scene(definition, GM, "Крепость")
        scenarios.update_scene(definition, GM, start, transitions=[{"to": end}])
        scenarios.set_initial_scene(definition, GM, start)
        scenarios.install_scenario(data, GM, definition)
        town = world.configure(data, GM, "locations", {"name": "Город", "kind": "Поселение", "public": True})
        bridge = world.configure(data, GM, "locations", {"name": "Мост", "kind": "Локация", "parent": town})
        world.put_npc(data, GM, {"name": "Тайный дозорный", "gm_notes": "PRIVATE_WATCH"},
                      {"location": town, "public": False})
        world.configure(data, GM, "auto", {"quest": True, "flag": True})
        world.set_flag(data, GM, "bridge", False)
        world.configure(data, GM, "routes", {
            "from": start, "to": end, "condition": {"flags": {"bridge": True}, "scene": end}})
        quest = world.create_quest(data, GM, "Починить мост", "Восстановить проход.", start, {
            "kind": "main", "character": "scout", "limit": 2, "open": {"reputation": {"target": target, "min": 1}},
            "stages": {
                "find": {"name": "Осмотр", "goals": {"inspect": {"name": "Осмотреть опоры"}}},
                "build": {"name": "Ремонт", "after": ["find"], "goals": {
                    "repair": {"name": "Починить опоры"}, "extra": {"name": "PRIVATE_GOAL", "public": False, "optional": True}}}},
            "outcomes": {"good": {"name": "Проход открыт", "status": world.SUCCESS, "reward": {
                "currency": 25, "reputation": {target: 3}, "flags": {"bridge": True}, "locations": [bridge], "scenes": [end]}},
                         "bad": {"name": "Ремонт сорван", "status": world.FAILURE}}})
        self.assertFalse(scenarios.available_transitions(data, GM))
        with self.assertRaises(ValueError):
            world.change_quest(data, GM, quest, "start")
        eco.adjust_reputation(data, GM, target, 1, character="scout", reason="Знакомство")
        world.change_quest(data, GM, quest, "start")
        self.assertNotIn("Починить опоры", str(world.public_state(data, GM, "scout")))
        with self.assertRaises(ValueError):
            world.change_quest(data, GM, quest, "goal", goal="repair")
        for goal in ("inspect", "repair"):
            world.change_quest(data, GM, quest, "goal", goal=goal)
        purse = eco.coins(eco._purse(data["characters"]["scout"]))
        world.change_quest(data, GM, quest, "finish", outcome="good")
        with self.assertRaises(ValueError):
            world.change_quest(data, GM, quest, "finish", outcome="good")
        self.assertEqual(eco.coins(eco._purse(data["characters"]["scout"])), purse+25)
        self.assertEqual(eco.reputation(data, "scout", target), 4)
        self.assertTrue(world.location_public(data, bridge))
        self.assertEqual(scenarios.available_transitions(data, GM), [end])
        world.change_quest(data, GM, quest, "start")
        world.change_quest(data, GM, quest, "finish", outcome="bad")
        self.assertEqual([run["outcome"] for run in data["scenario_progress"]["quest_runs"][quest]], ["good", "bad"])
        with self.assertRaises(ValueError):
            world.change_quest(data, GM, quest, "start")
        world.set_time(data, GM, 1500)
        self.assertEqual(eco.component(data)["clock"], 1)
        self.assertEqual(len(eco.component(data)["merchants"][merchant]["stock"]), 1)
        state = world.model(data)
        self.assertEqual([row["category"] for row in state["chronicle"]], ["flag", "flag", "quest", "quest"])
        journal = {"title": "Мост восстановлен", "location": bridge, "public": True}
        world.log_event(data, GM, journal)
        public = world.public_state(e.migrate_save(data), GM, "scout")
        self.assertEqual(public["chronicle"][0]["time"], 1500)
        self.assertNotIn("PRIVATE_", str(public))

    def test_world_streamlit_map_visibility_revisions_and_restore(self):
        from base64 import b64decode
        from io import BytesIO

        from PIL import Image

        import kalista_world as world
        from kalista_map_background import background
        from kalista_storage import StaleState

        with TemporaryDirectory() as directory:
            script, save, _ = self.prepare(Path(directory))
            blank, rev = load_current_state(save)
            payload = BytesIO()
            Image.new("RGB", (64, 64), "red").save(payload, format="PNG")
            card, _ = world.write_operation(save, GM, rev, world.save_map, "Площадь",
                                            payload=payload.getvalue(), public=True)
            snapshot = create_snapshot(save)
            gm = self.client(script)
            gm.radio(key="page").set_value("Мир")
            self.run_app(gm)
            self.widget(gm, "text_input", "Название локации").set_value("Ратуша")
            self.widget(gm, "checkbox", "Локация открыта игрокам").check()
            self.widget(gm, "multiselect", "Карты локации").set_value([card])
            self.button(gm, "Сохранить локацию")
            gm.radio(key="page").set_value("Карты мира")
            self.run_app(gm)
            self.choose(gm, "Редактируемая карта", card)
            self.widget(gm, "text_input", "Название объекта").set_value("Открытый колодец")
            self.choose(gm, "Видимость объекта", "discovered")
            self.button(gm, "Сохранить объект карты")
            self.widget(gm, "text_input", "Название объекта").set_value("PRIVATE_MARKER")
            self.choose(gm, "Видимость объекта", "hidden")
            self.button(gm, "Сохранить объект карты")
            stored, now = load_current_state(save)
            objects = world.model(stored)["objects"][card]
            marker = next(key for key, row in objects.items() if row["name"] == "Открытый колодец")
            self.choose(gm, "Объект карты", marker)
            self.widget(gm, "number_input", "X, м").set_value(2.0)
            self.choose(gm, "Видимость объекта", "hidden")
            self.button(gm, "Сохранить объект карты")
            modified, now = load_current_state(save)
            self.assertEqual(world.model(modified)["objects"][card][marker]["position"], [2., 0.])
            self.assertFalse(world.visible_objects(modified, card, public=True))
            self.choose(gm, "Видимость объекта", "discovered")
            world.write_operation(save, GM, now, world.set_flag, "changed", True)
            self.run_app(gm)
            self.assertTrue(self.widget(gm, "button", "Сохранить объект карты").disabled)
            self.button(gm, "Обновить форму")
            self.choose(gm, "Видимость объекта", "discovered")
            self.button(gm, "Сохранить объект карты")
            stored, now = load_current_state(save)
            with self.assertRaises(StaleState):
                world.write_operation(save, GM, rev, world.set_flag, "unused", True)
            with self.assertRaises(ValueError):
                world.write_operation(save, PLAYER, now, world.set_time, 60)
            self.assertEqual(load_current_state(save), (stored, now))
            _, now = world.write_operation(save, GM, now, world.put_object, card, {
                "name": "PRIVATE_ZONE", "kind": "Зона", "position": [5, -5],
                "second": [20, -20], "visibility": "gm"})
            cold, _ = load_current_state(save)
            raster = background(cold, card, public=True)["src"]
            with Image.open(BytesIO(b64decode(raster.split(",", 1)[1]))) as redacted:
                self.assertEqual(redacted.getpixel((10, 10)), (36, 33, 43))
                self.assertEqual(redacted.getpixel((50, 50)), (255, 0, 0))
            player = self.client(script, PLAYER)
            player.radio(key="player_section").set_value("Мир")
            self.run_app(player)
            content = " ".join(row.value for row in player.markdown)
            self.assertIn("Открытый колодец", content)
            self.assertNotIn("PRIVATE_", content)
            restore_snapshot(save, snapshot, now, e.migrate_save)
            restored, _ = load_current_state(save)
            self.assertEqual(restored["characters"], blank["characters"])
            self.assertEqual(world.model(restored)["locations"], {})
            self.assertEqual(world.model(restored)["objects"], {})

    def test_trade_funds_services_and_instance_transfer(self):
        from copy import deepcopy
        import kalista_economy as eco
        import kalista_items as items
        from kalista_characters import HERO_ID
        from проверка_исполнения_способностей import item_template
        from проверка_пользовательских_способностей import fixture

        data = fixture()
        ring = items.put_template(data, GM, item_template("Перстень", "Кольцо 1", price=3,
                                  rarity="Легендарный", abilities=["rage_strike"]))
        bread = items.put_template(data, GM, item_template("Хлеб", price=1, category="Расходник", stackable=True))
        merchant = eco.configure(data, GM, "merchants", dict(name="Ювелир", cash=20, buyback=.5,
                    stock={"ring": dict(template=ring, qty=1, fixed=200)},
                    services={"heal": dict(name="Лечение", kind="heal", price=10, amount=15),
                              "training": dict(name="Урок", kind="training", price=10)},
                    restock=dict(count=1, period=2, categories=["Расходник"])))
        eco.adjust_currency(data, GM, HERO_ID, 250, absolute=True, reason="Испытание")
        eco.transact(data, GM, HERO_ID, merchant, "buy", "ring", 1, expected_total=200, request="buy")
        actor = e.participant(data, "player")
        bought, = [row for row in actor["equipment_reserve"] if items.INSTANCE in row]
        identifier = bought["id"]
        bought[items.INSTANCE]["states"]["rage_strike"]["charges_left"] = 1
        bought["improvement_level"] = 2
        before = deepcopy(data)
        for operation, subject, cost in (("buy", "ring", 200), ("sell", "gear:"+identifier, 151)):
            with self.assertRaises(ValueError):
                eco.transact(data, GM, HERO_ID, merchant, operation, subject, 1,
                             expected_total=cost, request="invalid")
            broke_shop = deepcopy(data)
        eco.component(broke_shop)["merchants"][merchant]["cash"] = 0
        empty_cash = deepcopy(broke_shop)
        with self.assertRaisesRegex(ValueError, "торговца недостаточно"):
            eco.transact(broke_shop, GM, HERO_ID, merchant, "sell", "gear:"+identifier, 1,
                         expected_total=150, request="broke-shop")
        self.assertEqual(broke_shop, empty_cash)
        eco.transact(data, GM, HERO_ID, merchant, "sell", "gear:"+identifier, 1,
                     expected_total=150, request="sell")
        self.assertFalse(any(row.get("id") == identifier for row in items._rows(e.participant(data, "player"), "equipment")))
        eco.advance_period(data, GM, 2)
        stock = eco.component(data)["merchants"][merchant]["stock"]
        second, = [key for key, row in stock.items() if "instance" in row]
        self.assertEqual(stock[second]["instance"], bought)
        self.assertTrue(any(row.get("template") == bread for row in stock.values()))
        actor = e.participant(data, "player")
        actor["hp_current"] -= 20
        before_hp = actor["hp_current"]
        eco.transact(data, GM, HERO_ID, merchant, "service", "heal", 1, expected_total=10, request="heal")
        self.assertEqual(e.participant(data, "player")["hp_current"], before_hp+15)
        poor = deepcopy(data)
        bread_row = next(key for key, row in stock.items() if row.get("template") == bread)
        eco.adjust_currency(poor, GM, HERO_ID, 0, absolute=True, reason="Тест кошелька")
        before = deepcopy(poor)
        with self.assertRaisesRegex(ValueError, "Недостаточно"):
            eco.transact(poor, GM, HERO_ID, merchant, "buy", bread_row, 1, expected_total=100, request="poor")
        self.assertEqual(poor, before)
        eco.adjust_currency(data, GM, HERO_ID, 500, reason="Доплата")
        eco.transact(data, GM, HERO_ID, merchant, "buy", second, 1, expected_total=300, request="buy-back")
        returned = items._find(e.participant(data, "player"), identifier, "equipment")
        self.assertEqual(returned, bought)
        eco.transact(data, GM, HERO_ID, merchant, "service", "training", 1, expected_total=10, request="study")
        eco.approve(data, GM, "study", reason="Проведено")
        status = next(row["status"] for row in eco.component(data)["history"] if row.get("request") == "study")
        self.assertEqual(status, "completed")
        before = deepcopy(data)
        with self.assertRaisesRegex(ValueError, "уже обработана"):
            eco.transact(data, GM, HERO_ID, merchant, "service", "training", 1, expected_total=10, request="study")
        self.assertEqual(data, before)

    def test_economy_reputation_quest_unlock_and_factions(self):
        import kalista_economy as eco
        import kalista_items as items
        import kalista_scenarios as scenarios
        from kalista_characters import HERO_ID
        from проверка_исполнения_способностей import item_template

        data = campaign()
        if "scout" not in data["characters"]:
            from kalista_characters import register_character
            from kalista_player_model import create_character_sheet

            register_character(data, "scout", create_character_sheet("Дозорный"),
                               combat_token="character:scout", controller_role="player")
        faction = eco.configure(data, GM, "factions", {"name": "Орден", "ranks": ["Рыцарь"], "benefits": "Убежище"})
        target = "faction:"+faction
        region = eco.configure(data, GM, "regions", {"name": "Гавань", "pricing": {"all": 2}})
        key = items.put_template(data, GM, item_template("Свиток", price=1))
        eco.configure(data, GM, "settings", {"pricing": {"rarities": {"Обычный": 5}},
                      "price_basis": {key: ["rarity"]}})
        gate = dict(target=target, min=20)
        merchant = eco.configure(data, GM, "merchants", dict(name="Смотритель", faction=faction, region=region,
             stock={"open": dict(template=key, qty=None), "locked": dict(template=key, qty=1, hidden=True, gate=gate)},
             adjustments=[dict(gate=gate, factor=.5)]))
        adventure = scenarios.new_scenario(GM, "Гавань")
        scenarios.put_quest(adventure, GM, "duty", "Служба")
        start = scenarios.create_scene(adventure, GM, "Ворота", quest_ids=["duty"])
        end = scenarios.create_scene(adventure, GM, "Зал")
        scenarios.update_scene(adventure, GM, start, transitions=[{"to": end}])
        scenarios.set_initial_scene(adventure, GM, start)
        scenarios.install_scenario(data, GM, adventure)
        eco.configure(data, GM, "links", dict(event="quest", ref="duty",
                      rewards=[dict(target=target, character=HERO_ID, change=25)]))
        eco.configure(data, GM, "links", dict(event="transition", ref=start, to=end, gate=gate, character=HERO_ID))
        self.assertEqual(eco.quote(data, GM, HERO_ID, merchant, "buy", "open")["total"], 200)
        self.assertNotIn("locked", eco.shop_view(data, GM, HERO_ID)[0]["stock"])
        self.assertFalse(scenarios.available_transitions(data, GM))
        scenarios.set_quest_status(data, GM, "duty", "Выполнен")
        scenarios.set_quest_status(data, GM, "duty", "Выполнен")
        self.assertEqual(eco.reputation(data, HERO_ID, target), 25)
        self.assertEqual(eco.reputation(data, "scout", target), 0)
        eco.membership(data, GM, HERO_ID, faction, "Рыцарь", reason="Принятие")
        self.assertIn("locked", eco.shop_view(data, GM, HERO_ID)[0]["stock"])
        self.assertNotIn("locked", eco.shop_view(data, GM, "scout")[0]["stock"])
        self.assertEqual(eco.quote(data, GM, HERO_ID, merchant, "buy", "locked")["total"], 100)
        self.assertEqual(scenarios.available_transitions(data, GM), [end])
        with self.assertRaises(ValueError):
            eco.public_reputation(data, PLAYER, HERO_ID)

    def test_economy_streamlit_trade_revision_and_snapshot(self):
        import kalista_economy as eco
        import kalista_items as items
        from kalista_characters import assign_controller, character_bindings
        from kalista_storage import StaleState
        from проверка_исполнения_способностей import item_template

        with TemporaryDirectory() as directory:
            root = Path(directory)
            script, save, _ = self.prepare(root)
            data, rev = load_current_state(save)
            character = next(key for key, actor in data["characters"].items()
                             if key not in {"legacy:hero", "legacy:companion"} and actor.get("sheet_profile"))
            assign_controller(data, character, "player", "player")
            item = items.put_template(data, GM, item_template("Зелье дозора", price=1))
            eco.adjust_currency(data, GM, character, 200, absolute=True, reason="Начальный запас")
            write_state(save, data, rev, e.migrate_save)
            gm = self.client(script)
            gm.radio(key="page").set_value("Торговля")
            self.run_app(gm)
            self.widget(gm, "text_input", "Название торговца").set_value("Лавка")
            self.button(gm, "Сохранить торговца")
            self.choose(gm, "Товар из каталога", item)
            self.button(gm, "Сохранить товар")
            stored, rev = load_current_state(save)
            merchant, = eco.component(stored)["merchants"]
            line, = eco.component(stored)["merchants"][merchant]["stock"]
            snapshot = create_snapshot(save)
            player = self.client(script, PLAYER)
            player.radio(key="player_section").set_value("Торговля")
            self.run_app(player)
            if any(row.label == "Мой персонаж" for row in player.selectbox):
                self.choose(player, "Мой персонаж", next(token for token, key in
                            character_bindings(stored).items() if key == character))
            self.button(player, "Подтвердить сделку")
            self.assertFalse(list(player.error), [row.value for row in player.error])
            cold, current = load_current_state(save)
            self.assertEqual(eco.coins(eco._purse(cold["characters"][character])), 100)
            self.assertEqual(eco.component(cold)["merchants"][merchant]["stock"][line]["qty"], 0)
            with self.assertRaises(StaleState):
                eco.write_operation(save, PLAYER, rev, eco.transact, character, merchant, "buy", line, 1,
                                    expected_total=100, request="stale")
            with self.assertRaises(ValueError):
                eco.write_operation(save, PLAYER, current, eco.adjust_currency, character, 1, reason="Отказ")
            restore_snapshot(save, snapshot, current, e.migrate_save)
            restored, _ = load_current_state(save)
            self.assertEqual(restored, stored)

    def test_library_linked_package_install_and_conflicts(self):
        import kalista_abilities as abilities
        import kalista_enemy_generation as generator
        import kalista_enemy_templates as enemies
        import kalista_item_loot as loot
        import kalista_items as items
        import kalista_library as library
        import kalista_scenarios as scenarios
        from kalista_characters import register_character
        from kalista_player_model import create_character_sheet
        from kalista_storage import StaleState
        from проверка_исполнения_способностей import item_template
        from проверка_пользовательских_способностей import fixture

        source = fixture()
        ring = items.put_template(source, GM, item_template("Кольцо", "Кольцо 1", abilities=["rage_strike"],
                                  resources=["rage"], bonuses={"Броня": 3}), template_id="ring")
        crown = items.put_template(source, GM, item_template("Корона", "Шлем"), template_id="crown")
        items.put_set(source, GM, dict(name="Дозор", parts=[ring, crown], tiers=[
            dict(count=2, bonuses={"Броня": 4}, scaling={}, abilities=[], resources=[])]), set_id="guard")
        table = loot.put_table(source, GM, dict(name="Награда", rolls=0, empty_weight=0, entries=[
            dict(item=ring, minimum=1, maximum=1, weight=0, guaranteed=True)]))
        boss = enemies.put_template(source, GM, dict(name="Страж", level=20, equipment=[ring, crown],
                                    loot_table=table, phases={"call": {"trigger": "manual",
                                    "summon": {"template": "boss", "limit": 1}}}), template_id="boss")
        enemies.put_archetype(source, GM, "sentry", dict(name="Дозорный", tags=["guard"],
                               action="Удар", reach="Ближняя", damage="Физический", factors={}, equipment=[ring]))
        preset = generator.put_preset(source, GM, dict(name="Дозор", level=20, difficulty="Обычный", size=2,
                                      budget=5, max_properties=4, max_abilities=2, categories=["Артефакт"],
                                      archetype="sentry"))
        scout = create_character_sheet("Дозорный", mana_max=25, mana_current=1)
        register_character(source, "scout", scout, combat_token="character:scout-figure",
                           controller_role="player", controller_id="secret-controller")
        source["characters"]["scout"]["hp"] = 1
        scenario = scenarios.new_scenario(GM, "Застава")
        scenarios.put_enemy(scenario, GM, "guard", {"name": "Страж", "catalog_template": boss})
        gate = scenarios.create_scene(scenario, GM, "Ворота", opponents=[{"template": "guard"}], positions={"character:scout-figure": [5., 5.]})
        scenarios.set_initial_scene(scenario, GM, gate)
        scenarios.install_scenario(source, GM, scenario)
        package = library.capture(source, GM, [f"scenario:{scenario['id']}", f"generation:{preset}"],
                                  library.metadata("Набор стража"))
        self.assertEqual(len(package["nodes"]), 11)
        self.assertIn("set:guard", package["dependencies"]["enemy:boss"])
        self.assertIn("enemy:boss", package["dependencies"]["enemy:boss"])
        payload = library.export_json(GM, package)
        self.assertEqual(library.import_json(GM, payload), package)
        self.assertNotIn("secret-controller", payload)
        with self.assertRaisesRegex(ValueError, "повторяющийся"):
            library.import_json(GM, '{"version":1,"version":1}')
        for unauthorized in (lambda: library.capture(source, PLAYER, ["item:ring"], library.metadata("Нет")),
                             lambda: library.import_json(PLAYER, payload)):
            with self.assertRaises(ValueError):
                unauthorized()

        with TemporaryDirectory() as directory:
            path = Path(directory) / "kalista_save.json"
            destination = fixture()
            definitions = destination[abilities.COMPONENT]["resources"]
            definitions["rage"]["maximum"] = 7
            current = write_state(path, destination, revision(""), e.migrate_save)
            before = path.read_bytes()
            with self.assertRaisesRegex(ValueError, "занят"):
                library.install(path, GM, current, package)
            with self.assertRaises(StaleState):
                library.install(path, GM, revision(""), package)
            broken = json.loads(payload)
            del broken["nodes"]["resource:rage"]
            with self.assertRaisesRegex(ValueError, "Отсутствует зависимость"):
                library.install(path, GM, current, broken, "copy")
            self.assertEqual(path.read_bytes(), before)

            preview = library.preview_install(destination, GM, package, "copy")
            mapping, installed_rev = library.install(path, GM, current, package, "copy")
            self.assertEqual(mapping, preview)
            self.assertNotEqual(mapping["resource:rage"], "resource:rage")
            installed, _ = load_current_state(path)
            replacement = mapping["resource:rage"].split(":", 1)[1]
            self.assertEqual(installed[abilities.COMPONENT]["resources"][replacement]["maximum"], 5)
            self.assertEqual(installed[abilities.COMPONENT]["resources"]["rage"]["maximum"], 7)
            self.assertEqual(source[abilities.COMPONENT]["resources"]["rage"]["maximum"], 5)
            new_scout = installed["characters"]["scout"]
            self.assertEqual(new_scout["hp"], new_scout["hp_max"])
            self.assertEqual(new_scout["mana_current"], 25)
            self.assertEqual(installed["controllers"]["scout"], {"id": "gm", "role": "gm"})
            self.assertEqual(installed["positions"]["character:scout"], [5., 5.])
            self.assertEqual(generator.presets(installed)[preset]["archetype"], "sentry")
            scenarios.start_encounter(installed, GM)
            guard = installed["enemies"][0]
            self.assertEqual(guard[abilities.OWNER_STATE]["resources"][replacement]["current"], 3)
            self.assertEqual(len(list(items.set_bonuses(installed, guard))), 1)

            with self.assertRaises(ValueError):
                library.install(path, PLAYER, installed_rev, package, "replace")
            snapshot = library.capture(source, GM, ["resource:rage"], library.metadata("Ресурс"))
            _, after = library.install(path, GM, installed_rev, snapshot, "replace")
            same, unchanged = library.install(path, GM, after, snapshot)
            self.assertEqual((same, unchanged), ({"resource:rage": "resource:rage"}, after))

    def test_library_streamlit_capture_find_copy_batch_install_and_reload(self):
        import kalista_abilities as abilities
        import kalista_library as library
        from kalista_campaigns import campaign_save_path
        from kalista_storage import StaleState

        with TemporaryDirectory() as directory:
            root = Path(directory)
            script, save, _ = self.prepare(root)
            data, rev = load_current_state(save)
            abilities.put_resource(data, GM, dict(name="Жар", description="Запас",
                                  maximum=10, initial=2, restore={}, reset={},
                                  maximum_scaling={"mode": "linear", "rate": 1}), resource_id="heat")
            write_state(save, data, rev, e.migrate_save)
            target = create_campaign(root / "campaigns", campaign())
            gm = self.client(script)
            gm.radio(key="page").set_value("Библиотека")
            self.run_app(gm)
            self.widget(gm, "radio", "Раздел библиотеки").set_value("Из кампании")
            self.run_app(gm)
            self.widget(gm, "multiselect", "Определения текущей кампании").set_value(["resource:heat"])
            self.run_app(gm)
            self.button(gm, "Сохранить в библиотеку")

            path = root / "component_library" / "library.json"
            state, saved_rev = library.read(path, GM)
            original, = state["entries"]
            with self.assertRaises(ValueError):
                library.read(path, PLAYER)
            with self.assertRaises(StaleState):
                library.update(path, GM, revision(""), {None: state["entries"][original]})
            self.widget(gm, "radio", "Раздел библиотеки").set_value("Записи")
            self.run_app(gm)
            self.widget(gm, "text_input", "Поиск по названию").set_value("жар")
            self.run_app(gm)
            self.widget(gm, "multiselect", "Записи для просмотра и установки").set_value([original])
            self.run_app(gm)
            self.assertTrue(list(gm.table))
            self.widget(gm, "text_input", "Название записи").set_value("Жар дозора")
            self.button(gm, "Копировать запись или пакет")
            state, _ = library.read(path, GM)
            self.assertEqual(len(state["entries"]), 2)
            with self.assertRaises(StaleState):
                library.restore(path, GM, saved_rev)
            self.widget(gm, "multiselect", "Записи для просмотра и установки").set_value(list(state["entries"]))
            self.run_app(gm)
            self.widget(gm, "text_input", "Добавить теги").set_value("дозор")
            self.button(gm, "Предпросмотр массовых правок")
            self.button(gm, "Подтвердить массовые правки")
            self.choose(gm, "Целевая кампания", target)
            self.button(gm, "Предпросмотр установки")
            self.button(gm, "Установить в кампанию")
            self.assertFalse(list(gm.error), [row.value for row in gm.error])
            installed, _ = load_current_state(campaign_save_path(root / "campaigns", target))
            self.assertEqual(list(installed[abilities.COMPONENT]["resources"]), ["heat"])
            fresh = self.client(script)
            fresh.radio(key="page").set_value("Библиотека")
            self.run_app(fresh)
            reopened, recent = library.read(path, GM)
            self.assertTrue(all(pack["metadata"]["tags"] == ["дозор"] for pack in reopened["entries"].values()))
            player = self.client(script, PLAYER)
            self.assertNotIn("Библиотека", player.radio(key="player_section").options)
            previous = library.restore(path, GM, recent)
            self.assertTrue(all(not pack["metadata"]["tags"] for pack in previous["entries"].values()))
            self.assertEqual(library.read(path, GM)[0], previous)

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
