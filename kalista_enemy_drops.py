"""Independent rolls and transfer of the actual equipment from a defeated enemy."""
from copy import deepcopy
from random import Random

import kalista_abilities as a
import kalista_items as items
from kalista_enemy_templates import GEAR, INSTANCE, _gm_enemy
from kalista_rarity import RARITIES

KEY = "enemy_drops"
DEFAULT = dict(chances=dict(zip(RARITIES, (60, 35, 15, 5, 1))), improvement_factor=.8, luck=1.0)


def settings(data):
    return data.get(KEY, DEFAULT)


def validate_settings(record):
    a._object(record, {"chances", "improvement_factor", "luck"}, "Выпадение экипировки")
    a._object(record["chances"], RARITIES, "Вероятности редкостей")
    previous = 100
    for rarity in RARITIES:
        value = record["chances"][rarity]
        a._number(value, rarity, 0, previous)
        previous = value
    a._number(record["improvement_factor"], "Коэффициент улучшения", 0, 1)
    a._number(record["luck"], "Удача добычи", 0, 100)


def put_settings(data, identity, record):
    a._gm(identity)
    items._outside(data)
    validate_settings(record)
    data[KEY] = deepcopy(record)


def validate_rule(rule):
    a._object(rule, {"mode", "improvement"}, "Правило экземпляра", {"percent"})
    a._choice(rule["mode"], {"standard", "custom", "always", "never"}, "Способ выпадения")
    a._integer(rule["improvement"], "Степень улучшения", 0, 100)
    if rule["mode"] == "custom":
        a._number(rule.get("percent"), "Индивидуальная вероятность", 0, 100)
    elif "percent" in rule:
        raise ValueError("Процент задаётся только для индивидуального правила")


def configure(data, identity, token, item_id, rule):
    items._outside(data)
    item = items._find(_gm_enemy(data, identity, token), item_id, "equipment")
    validate_rule(rule)
    item["drop_rule"] = deepcopy(rule)


def chance(data, item):
    rule = item.get("drop_rule", {"mode": "standard", "improvement": item.get("improvement_level", 0)})
    mode = rule["mode"]
    if mode != "standard":
        return {"always": 100, "never": 0, "custom": rule.get("percent")}[mode]
    config = settings(data)
    return min(100, config["chances"][item["rarity"]] *
               config["improvement_factor"] ** rule["improvement"] * config["luck"])


def roll(data, enemy, battle_id, *, rng=None):
    if not enemy.get(INSTANCE, {}).get("rewarded"):
        return []
    rng = rng if rng is not None else Random(f"{battle_id}:equipment:{enemy['id']}")
    return [item["id"] for item in enemy[GEAR]["equipment"]
            if item["equipped"] and rng.random()*100 < chance(data, item)]


def source_enemy(data, enemy_id):
    return next((enemy for enemy in data.get("defeated_enemies", ())
                 if enemy["id"] == enemy_id and INSTANCE in enemy), None)


def pending_items(data, draft):
    if "equipment" not in draft:
        return {}
    record = draft["equipment"]
    enemy = source_enemy(data, record["enemy"])
    if enemy is None:
        return {}
    return {item["id"]: item for item in enemy[GEAR]["equipment"] if item["id"] in record["ids"]}


def transfer(data, draft, selected, recipient):
    from kalista_ability_runtime import TIMED, _remove, _timed_actors
    from kalista_characters import character_bindings, equipment_owner
    from kalista_growth import rebind

    available = pending_items(data, draft)
    items._refs(selected, available, "Экземпляры добычи")
    actor = items._sheet(data, recipient)
    token = next(token for token, key in character_bindings(data).items() if key == recipient)
    owner = equipment_owner(data, token)
    if not selected:
        return
    record = draft["equipment"]
    enemy = source_enemy(data, record["enemy"])
    source_token = f"enemy:{enemy['id']}"
    sources = {"item:"+key for key in selected}
    for target, combatant in _timed_actors(data):
        for row in list(combatant.get(TIMED, ())):
            if row["owner"] == source_token and row.get("item_source") in sources:
                _remove(data, target, row)
    for key in selected:
        item = available[key]
        enemy[GEAR]["equipment"].remove(item)
        item["equipped"] = False
        rule = item.pop("drop_rule", None)
        if rule is not None:
            item["improvement_level"] = rule["improvement"]
        item["enemy_origin"] = enemy["id"]
        if "growth" in item:
            rebind(item, owner, items._level(actor))
        items._add_instance(actor, item, owner)
    record["transferred"].extend(selected)
