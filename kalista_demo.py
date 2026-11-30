"""Original, optional demonstration campaign, built with the normal Atlas APIs."""
from pathlib import Path

import kalista_abilities as abilities
import kalista_economy as economy
import kalista_engine as engine
import kalista_items as items
import kalista_library as library
import kalista_scenarios as scenarios
import kalista_world as world
from kalista_auth import Identity
from kalista_campaigns import create_campaign
from kalista_characters import COMPANION_ID, assign_controller, register_character
from kalista_player_model import create_character_sheet
from kalista_map_background import catalog

GM = Identity("gm", "gm")
NAME = "Фонарь на переправе"


def demonstration():
    data = engine.migrate_save(engine.DEFAULT)
    for token, name in (("player", "Резерв 1"), ("ally", "Резерв 2")):
        actor = engine.participant(data, token)
        actor["name"] = name
        actor[engine.hp_fields(actor)[0]] = 0
        engine.exclude_from_queue(data, token)
    assign_controller(data, COMPANION_ID, "gm")
    for ident, name, role in (("lina", "Лина Вереск", "player"), ("oren", "Орен Маяк", "gm")):
        strike = engine.action_template("Удар дорожным посохом", amount=38, reach="Ближняя")
        sheet = create_character_sheet(name, level=2, base_stats={"Выносливость": 4},
                                       actions=[strike], currency={"gold": 3})
        register_character(data, ident, sheet, combat_token=f"character:{ident}", controller_role=role)
    ability = dict(name="Перевязка", description="Восстанавливает 18 HP владельцу.", activation="active",
                   trigger="manual", conditions=None, targets=["owner"], chance=1,
                   effects=[dict(id="heal", kind="heal", value=18)], costs={}, cooldown=0,
                   charges=0, limits={}, enabled=True)
    abilities.put_ability(data, GM, {**ability, "name": "Походная помощь", "cooldown": 1}, ability_id="first-aid")
    abilities.put_ability(data, GM, ability, ability_id="bandage")
    abilities.assign_ability(data, GM, "oren", "first-aid")
    base = dict(description="", rarity="Обычный", price=1, min_level=1, abilities=[], resources=[],
                scaling={}, charges=0)
    armor = items.put_template(data, GM, dict(base, name="Стёганый дорожный жилет", category="Броня",
                                slot="Нагрудник", bonuses={"Броня": 12}, stackable=False, use_ability=None))
    bandage = items.put_template(data, GM, dict(base, name="Льняная повязка", category="Расходник",
                                  slot="", bonuses={}, stackable=True, use_ability="bandage"))
    items.grant_items(data, GM, ["lina", "oren"], {armor: 1, bandage: 2})
    for ident in ("lina", "oren"):
        equipment = data["characters"][ident]["sheet_profile"]["equipment"]
        items.equip_item(data, GM, ident, equipment[0]["id"])
    scenario = scenarios.new_scenario(GM, NAME, "Верните свет на переправу. Торговец ждёт отряд у ворот.")
    start = scenarios.create_scene(scenario, GM, "Ворота переправы", summary="Спросите торговца о фонаре.")
    encounter = scenarios.create_scene(scenario, GM, "Старый настил", summary="Два часовых мешают пройти.")
    end = scenarios.create_scene(scenario, GM, "Маячная будка", summary="Зажгите фонарь и завершите квест.")
    foe = engine.gen_enemy(1, "Мелкий", False)
    foe.update(name="Сумеречный дозорный", level=1, initiative=1, hp=32, hp_max=32,
               actions=[engine.action_template("Толчок", amount=12)])
    scenarios.put_enemy(scenario, GM, "patrol", foe)
    scenarios.update_scene(scenario, GM, start, transitions=[dict(to=encounter)])
    scenarios.update_scene(scenario, GM, encounter, opponents=[dict(template="patrol", position=[2, 0]),
                           dict(template="patrol", position=[3, 0])],
                           positions={"character:lina": [0, 0], "character:oren": [0, 2]},
                           transitions=[dict(to=end, victory=True)])
    if any(row["id"] == "atlas-crossing" for row in catalog()):
        scenarios.put_map(scenario, GM, "atlas-crossing", [0, 0], [100, 0], 5)
        scenarios.update_scene(scenario, GM, encounter, map_id="atlas-crossing")
    scenarios.set_initial_scene(scenario, GM, start)
    scenarios.install_scenario(data, GM, scenario)
    location = world.configure(data, GM, "locations", dict(name="Переправа", kind="Локация", public=True))
    world.select_location(data, GM, location)
    economy.configure(data, GM, "merchants", dict(name="Торговец у ворот", cash=500, scene=start,
                      stock={"cloth": dict(template=bandage, qty=4, fixed=30)}))
    world.create_quest(data, GM, "Вернуть свет", "Зажгите фонарь после перехода.", start, {
        "kind": "main", "stages": {"lamp": {"name": "Фонарь", "goals": {"light": {"name": "Зажечь фонарь"}}}},
        "outcomes": {"complete": {"name": "Переправа открыта", "status": world.SUCCESS,
                                  "reward": {"xp": 80, "currency": 30}}}})
    world.log_event(data, GM, dict(title="Дозор прибыл на переправу", public=True, location=location))
    package = library.capture(data, GM, [f"item:{bandage}"], dict(name="Походная аптечка",
                               description="Пример пакета с зависимостью от способности.",
                               tags=["демо"], category="Пример", notes=""))
    return data, package


def install(directory):
    data, package = demonstration()
    path = Path(directory) / "component_library" / "library.json"
    existing, current = library.read(path, GM)
    if "atlas-demo-kit" not in existing["entries"]:
        library.update(path, GM, current, {"atlas-demo-kit": package})
    return create_campaign(Path(directory) / "campaigns", data, name=NAME,
                           description="Учебный отряд, торговец, столкновение, квест и библиотека.")
