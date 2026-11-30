"""GM-only scenario definitions and independent campaign playthroughs."""
from copy import deepcopy
import re
from uuid import NAMESPACE_URL, uuid4, uuid5

import kalista_engine as engine
from kalista_auth import Identity
from kalista_characters import character_bindings
from kalista_map import ensure_positions, point
from kalista_map_background import assign_map, calibration, catalog, ensure_backgrounds
from kalista_quests import STATUSES
from kalista_rarity import validate_rarity


def _gm(identity):
    if not isinstance(identity, Identity) or identity.role != "gm":
        raise ValueError("Сценарий доступен ведущему")


def _text(value, required=False):
    if not isinstance(value, str) or required and not value.strip():
        raise ValueError("Ожидается текст сценария")
    return value


def _valid_id(value):
    return isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,127}", value) is not None


def _ids(values, collection, label):
    if not isinstance(values, list) or any(not isinstance(key, str) or key not in collection for key in values):
        raise ValueError("Некорректные ссылки: " + label)
    if len(set(values)) != len(values):
        raise ValueError("Повторяющийся ID: " + label)


def new_scenario(identity, name, description="", *, gm_notes=""):
    _gm(identity)
    return dict(id=uuid4().hex, name=_text(name, True), description=_text(description),
                gm_notes=_text(gm_notes), initial_scene_id="", scenes={}, npcs={},
                enemies={}, maps={}, quests={})


def update_description(definition, identity, name, description="", gm_notes=""):
    _change(definition, identity, lambda candidate: candidate.update(
        name=_text(name, True), description=_text(description), gm_notes=_text(gm_notes),
    ))


def copy_definition(definition, identity):
    """Export or import the description alone, with no campaign state."""
    _gm(identity)
    _validate_definition(definition)
    return deepcopy(definition)



def _scene_record(scene, status="Подготовка"):
    fields = ("id", "name", "location", "summary", "gm_notes", "npc_ids")
    return {**{key: deepcopy(scene[key]) for key in fields}, "status": status, "result": ""}


def _validate_enemy(enemy):
    if "catalog_template" in enemy:
        from kalista_abilities import _id

        _id(enemy["catalog_template"], "Шаблон каталога противников")
        if set(enemy) != {"name", "catalog_template"}:
            raise ValueError("Неверная ссылка на шаблон каталога противников")
        _text(enemy.get("name"), True)
        return
    engine.validate_tree(enemy, dict(name="", hp=0, hp_max=1, armor=0, attack_damage=0,
                                     attack_type="", initiative=0, resists={}, equipment=[],
                                     is_elite=False, is_boss=False, side=""))
    _text(enemy.get("name"), True)
    for row in enemy.get("equipment", []):
        if not isinstance(row, dict):
            raise ValueError("Неверное снаряжение противника")
        _text(row.get("name"), True)
    for key in ("hp", "hp_max", "armor", "attack_damage", "initiative"):
        engine.nonnegative_int(enemy.get(key), key)
    engine.xp_needed(enemy.get("level"))
    if not 0 < enemy["hp"] <= enemy["hp_max"] or enemy["attack_type"] not in engine.DAMAGE_TYPES:
        raise ValueError("Некорректные боевые параметры шаблона")
    if enemy.get("side", "Враг") != "Враг" or not set(engine.ELEMENTS) <= enemy.get("resists", {}).keys():
        raise ValueError("Некорректная сторона или сопротивления противника")
    for value in enemy["resists"].values():
        engine.validate_tree(value, 0.0)
    if "mana_max" in enemy or "mana_current" in enemy:
        for key in ("mana_max", "mana_current"):
            engine.nonnegative_int(enemy.get(key), key)
        if enemy["mana_current"] > enemy["mana_max"]:
            raise ValueError("Мана выше максимума")
    engine.validate_character_actions(deepcopy(enemy.get("actions", [])))


def _validate_reward(item):
    engine.validate_tree(item, dict(name="", type="", qty=0, desc=""))
    _text(item.get("name"), True)
    _text(item.get("type"), True)
    _text(item.get("desc"))
    engine.nonnegative_int(item.get("qty"), "Количество")
    if not 1 <= item["qty"] <= 100:
        raise ValueError("Количество награды вне диапазона")
    validate_rarity(item)
    engine.validate_item_use(item.get("use"))
    if item.get("gear"):
        gear = item["gear"]
        engine.validate_tree(gear, dict(slot="", root_bonuses={}, ally_bonuses={}))
        _text(gear.get("slot"), True)
        for key in ("root_bonuses", "ally_bonuses"):
            if not isinstance(gear.get(key), dict):
                raise ValueError("Некорректное снаряжение награды")


def _validate_definition(definition, *, ready=False):
    fields = {"id", "name", "description", "gm_notes", "initial_scene_id", "scenes",
              "npcs", "enemies", "maps", "quests"}
    if not isinstance(definition, dict) or definition.keys() != fields:
        raise ValueError("Повреждено описание сценария")
    for key in ("id", "name", "description", "gm_notes", "initial_scene_id"):
        _text(definition[key], key in ("id", "name"))
    if not _valid_id(definition["id"]):
        raise ValueError("Неверный ID сценария")
    for key in ("scenes", "npcs", "enemies", "maps", "quests"):
        records = definition[key]
        if not isinstance(records, dict) or any(not _valid_id(k) or not isinstance(v, dict) for k, v in records.items()):
            raise ValueError("Повреждён раздел сценария: " + key)
    scenes, npcs = definition["scenes"], definition["npcs"]
    if (ready or definition["initial_scene_id"]) and definition["initial_scene_id"] not in scenes:
        raise ValueError("Начальная сцена не найдена")
    for key, npc in npcs.items():
        if npc.get("id") != key:
            raise ValueError("Несовпадение ID NPC")
        _text(npc.get("biography", ""))
        _text(npc.get("character_id", ""))
        if isinstance(npc.get("combat"), dict):
            engine.validate_character_actions(deepcopy(npc["combat"].get("actions", [])))
    for key, quest in definition["quests"].items():
        if quest.get("id") != key:
            raise ValueError("Несовпадение ID квеста")
        _text(quest.get("name"), True)
        _text(quest.get("desc"))
        if quest.get("status") not in STATUSES or type(quest.get("visible", True)) is not bool:
            raise ValueError("Неверный статус квеста")
    for enemy in definition["enemies"].values():
        _validate_enemy(enemy)
    assets = {asset["id"]: asset for asset in catalog()} if definition["maps"] else {}
    for map_key, record in definition["maps"].items():
        if map_key not in assets:
            raise ValueError("Карта отсутствует в библиотеке")
        _validate_map(assets[map_key], record)
    for key, scene in scenes.items():
        if scene.get("id") != key:
            raise ValueError("Несовпадение ID сцены")
        _text(scene.get("name"), True)
        _ids(scene.get("npc_ids"), npcs, "NPC")
        _ids(scene.get("quest_ids"), definition["quests"], "квесты")
        engine.validate_tree(scene, dict(map_id="", opponents=[], positions={}, rewards=[], transitions=[]))
        for field in ("location", "summary", "gm_notes", "map_id", "opponents", "positions", "rewards", "transitions"):
            if field not in scene:
                raise ValueError("Неполная сцена")
        if scene["map_id"] and scene["map_id"] not in definition["maps"]:
            raise ValueError("Карта сцены не найдена")
        for entry in scene["opponents"]:
            if not isinstance(entry, dict) or not _valid_id(entry.get("template")) or entry["template"] not in definition["enemies"]:
                raise ValueError("Шаблон противника не найден")
            if "position" in entry:
                point(entry["position"])
            if "level" in entry:
                if "catalog_template" not in definition["enemies"][entry["template"]]:
                    raise ValueError("Замена уровня доступна для шаблона каталога")
                engine.xp_needed(entry["level"])
            if "loot_table" in entry:
                from kalista_abilities import _id

                if "catalog_template" not in definition["enemies"][entry["template"]]:
                    raise ValueError("Замена таблицы доступна для шаблона каталога")
                _id(entry["loot_table"], "Таблица добычи столкновения")
        for position in scene.get("positions", {}).values():
            point(position)
        for reward in scene.get("rewards", []):
            _validate_reward(reward)
        transitions = scene.get("transitions", [])
        if not isinstance(transitions, list) or any(not isinstance(entry, dict) for entry in transitions):
            raise ValueError("Повреждены переходы")
        _ids([entry.get("to") for entry in transitions], scenes, "переходы")
        for entry in transitions:
            if entry["to"] == key or type(entry.get("victory", False)) is not bool:
                raise ValueError("Некорректный переход")
            if entry.get("victory") and not scene["opponents"]:
                raise ValueError("У перехода нет боевого столкновения")
            if "quest" in entry and (not _valid_id(entry["quest"]) or entry["quest"] not in definition["quests"] or entry.get("status") not in STATUSES):
                raise ValueError("Некорректное условие квеста")
    engine.validate_campaign(dict(scenes=[_scene_record(row) for row in scenes.values()],
                                  npcs=list(npcs.values()), active_scene_id=""))


def _validate_map(asset, record):
    map_id = asset["id"]
    if record.keys() != {"calibration", "walls"}:
        raise ValueError("Повреждены параметры карты")
    data = {"battle_maps": {"calibrations": {map_id: record.get("calibration")},
                            "obstacles": {"map:" + map_id: record.get("walls", [])}}}
    ensure_backgrounds(data)
    cfg = record["calibration"]
    calibration(cfg["first"], cfg["second"], cfg["distance_m"], asset["width"], asset["height"])


def _change(definition, identity, operation):
    _gm(identity)
    candidate = deepcopy(definition)
    result = operation(candidate)
    _validate_definition(candidate)
    definition.update(candidate)
    return result


def _put(definition, identity, collection, key, record, *, update=False):
    if not _valid_id(key):
        raise ValueError("Неверный ID записи")

    def put(candidate):
        records = candidate[collection]
        if (key in records) != update:
            raise ValueError("ID уже существует или запись не найдена")
        records[key] = deepcopy(record)
        return key

    return _change(definition, identity, put)


def create_scene(definition, identity, name, *, scene_id=None, **fields):
    key = uuid4().hex if scene_id is None else scene_id
    record = dict(id=key, name=name, location="", summary="", gm_notes="", npc_ids=[],
                  quest_ids=[], map_id="", opponents=[], positions={}, rewards=[], transitions=[])
    if fields.keys() - (record.keys() - {"id", "name"}):
        raise ValueError("Неизвестное поле сцены")
    record.update(fields)
    return _put(definition, identity, "scenes", key, record)


def update_scene(definition, identity, scene_id, **changes):
    record = get_scene(definition, identity, scene_id)
    if changes.keys() - (record.keys() - {"id"}):
        raise ValueError("Неизвестное поле сцены")
    return _put(definition, identity, "scenes", scene_id, {**record, **changes}, update=True)


def list_scenes(definition, identity):
    _gm(identity)
    return deepcopy(list(definition["scenes"].values()))


def get_scene(definition, identity, scene_id):
    _gm(identity)
    if not _valid_id(scene_id) or scene_id not in definition["scenes"]:
        raise ValueError("Сцена не найдена")
    return deepcopy(definition["scenes"][scene_id])


def set_initial_scene(definition, identity, scene_id):
    _change(definition, identity, lambda candidate: candidate.update(initial_scene_id=scene_id))


def put_npc(definition, identity, npc_id, name, *, update=False, **fields):
    _gm(identity)
    allowed = {"role", "location", "description", "public_notes", "gm_notes", "biography",
               "character_id", "side", "combat"}
    if fields.keys() - allowed:
        raise ValueError("Неизвестное поле NPC")
    record = deepcopy(definition["npcs"].get(npc_id)) if update else None
    if record is None:
        record = engine.create_npc({"npcs": []}, name)
    record.update(**fields, id=npc_id, name=name)
    return _put(definition, identity, "npcs", npc_id, record, update=update)


def put_enemy(definition, identity, template_id, enemy, *, update=False):
    _gm(identity)
    if not isinstance(enemy, dict):
        raise ValueError("Ожидается шаблон противника")
    record = deepcopy(enemy)
    for key in ("id", "effects", "dots", "source_npc_id"):
        record.pop(key, None)
    return _put(definition, identity, "enemies", template_id, record, update=update)


def put_quest(definition, identity, quest_id, name, desc="", *, status="Ожидание", visible=True, update=False):
    return _put(definition, identity, "quests", quest_id,
                dict(id=quest_id, name=name, desc=desc, status=status, visible=visible), update=update)


def put_map(definition, identity, map_id, first, second, distance_m, *, walls=(), update=False):
    _gm(identity)
    asset = next((item for item in catalog() if item["id"] == map_id), None)
    if asset is None:
        raise ValueError("Карта отсутствует в библиотеке")
    record = dict(calibration=calibration(first, second, distance_m, asset["width"], asset["height"]),
                  walls=list(walls))
    return _put(definition, identity, "maps", map_id, record, update=update)


def _definition(data):
    if "scenario" not in data:
        raise ValueError("В кампании нет сценария")
    return data["scenario"]


def _projection(data, definition):
    statuses = {row["id"]: (row["status"], row["result"]) for row in data["scenes"]}
    data["scenes"] = []
    for scene in definition["scenes"].values():
        status, result = statuses.get(scene["id"], ("Подготовка", ""))
        data["scenes"].append(dict(_scene_record(scene, status), result=result))
    data["npcs"] = deepcopy(list(definition["npcs"].values()))


def validate_scenario(data):
    """Check optional schema-34 fields without changing the loaded state."""
    if "scenario" not in data and "scenario_progress" not in data:
        return
    if data.get("schema_version") != engine.CURRENT_SCHEMA_VERSION:
        raise ValueError("Сценарий требует актуальной схемы кампании")
    definition = data.get("scenario")
    _validate_definition(definition, ready=True)
    progress = data.get("scenario_progress")
    fields = {"visited", "completed", "quests", "outcomes", "encounter", "finished"}
    optional = {"quest_runs"} if "world" in data else set()
    if not isinstance(progress, dict) or not fields <= progress.keys() or progress.keys() - fields - optional:
        raise ValueError("Повреждено прохождение сценария")
    scenes = definition["scenes"]
    for key in ("visited", "completed"):
        _ids(progress[key], scenes, key)
    if not set(progress["completed"]) <= set(progress["visited"]):
        raise ValueError("Завершённая сцена не посещена")
    if not isinstance(progress["quests"], dict) or progress["quests"].keys() != definition["quests"].keys():
        raise ValueError("Некорректное состояние квестов сценария")
    if any(value not in STATUSES for value in progress["quests"].values()):
        raise ValueError("Некорректный статус квеста")
    outcomes = progress["outcomes"]
    if (not isinstance(outcomes, dict) or not outcomes.keys() <= set(progress["visited"])
            or any(value not in ("victory", "ended") for value in outcomes.values())):
        raise ValueError("Некорректный итог столкновения")
    active = data["active_scene_id"]
    if (type(progress["finished"]) is not bool or active not in progress["visited"]
            or progress["finished"] and active not in progress["completed"]):
        raise ValueError("Некорректное состояние прохождения")
    if ({row["id"] for row in data["scenes"]} != scenes.keys()
            or {npc["id"]: npc for npc in data["npcs"]} != definition["npcs"]):
        raise ValueError("Состав кампании и сценарий расходятся")
    if any(_scene_record(scenes[row["id"]], row["status"]) != dict(row, result="")
           for row in data["scenes"]):
        raise ValueError("Поля сцены изменены вне сценария")
    if {row["id"] for row in data["scenes"] if row["status"] == "Завершена"} != (
            set(progress["completed"]) - {active}):
        raise ValueError("Статусы сцен сценария расходятся")
    for npc in definition["npcs"].values():
        if npc.get("character_id") and npc["character_id"] not in data["characters"]:
            raise ValueError(f"NPC «{npc['name']}» ссылается на лист, которого нет в кампании")
    tokens = character_bindings(data)
    for scene in scenes.values():
        if scene.get("positions", {}).keys() - tokens.keys():
            raise ValueError(f"В расстановке сцены «{scene['name']}» есть персонаж из другого состава")
    encounter = progress["encounter"]
    if bool(encounter) != data["combat_active"]:
        raise ValueError("Столкновение и состояние боя расходятся")
    if encounter is not None:
        known = {row["id"] for row in data["enemies"]}
        ids = encounter.get("enemy_ids") if isinstance(encounter, dict) else None
        if (not isinstance(ids, list) or not ids or any(type(key) is not int or key not in known for key in ids)
                or len(ids) != len(set(ids)) or encounter.get("scene") != active or active in outcomes
                or encounter.get("battle_id") != (data.get("battle_rewards") or {}).get("id")):
            raise ValueError("Повреждена привязка столкновения")
        snapshot = encounter.get("reward_scene")
        if not isinstance(snapshot, dict) or snapshot.get("id") != active or not isinstance(encounter.get("rewards"), list):
            raise ValueError("Повреждены награды столкновения")
        _text(snapshot.get("name"), True)
        for item in encounter["rewards"]:
            _validate_reward(item)


def _publish(data, candidate):
    engine.validate_current_save(candidate)
    data.update(candidate)


def _activate(data, scene_id):
    previous = data["active_scene_id"]
    engine._activate_scene(data, scene_id)
    if previous:
        engine.scene_record(data, previous)["status"] = "Завершена"
        removed = {f"enemy:{enemy['id']}" for enemy in data["enemies"]
                   if enemy.get("scenario_scene_id") == previous}
        if "enemy_templates" in data:
            from kalista_ability_runtime import TIMED, _remove, _timed_actors

            for token, actor in _timed_actors(data):
                for effect in list(actor.get(TIMED, ())):
                    if effect["owner"] in removed:
                        _remove(data, token, effect)
        data["enemies"] = [enemy for enemy in data["enemies"] if f"enemy:{enemy['id']}" not in removed]
        data["initiative_overrides"] = {token: value for token, value in data["initiative_overrides"].items()
                                        if token not in removed}
        data["distances"] = {pair: value for pair, value in data["distances"].items()
                             if not removed.intersection(pair.split("|"))}
        data["turn_excluded"] = [token for token in data.get("turn_excluded", []) if token not in removed]
    progress = data["scenario_progress"]
    if scene_id not in progress["visited"]:
        progress["visited"].append(scene_id)
    scene = data["scenario"]["scenes"][scene_id]
    for quest_id in scene["quest_ids"]:
        if progress["quests"][quest_id] == "Ожидание" and quest_id not in data.get("world", {}).get("quests", {}):
            progress["quests"][quest_id] = "Активен"
    _configure_scene_map(data, scene)


def _configure_scene_map(data, scene):
    scene_id = scene["id"]
    ensure_backgrounds(data)
    if scene["map_id"]:
        record = data["scenario"]["maps"][scene["map_id"]]
        data["battle_maps"]["calibrations"][scene["map_id"]] = deepcopy(record["calibration"])
        layer = "map:"+scene["map_id"]
        table = data["battle_maps"]["obstacles"]
        managed = [wall for wall in table.get(layer, []) if wall["id"].startswith("world:")]
        table[layer] = deepcopy(record["walls"]) + managed
    assign_map(data, scene["map_id"])
    data["distance_mode"] = "meters" if scene["map_id"] or scene["positions"] or any(
        "position" in placement for placement in scene["opponents"]
    ) else "legacy"
    ensure_positions(data)
    data["positions"].update({token: point(value) for token, value in scene["positions"].items()})
    data["battle_maps"]["scene_displays"][scene_id] = scene["map_id"]


def install_scenario(data, identity, definition):
    _gm(identity)
    _validate_definition(definition, ready=True)
    if data["combat_active"] or "scenario" in data or data["scenes"] or data["npcs"]:
        raise ValueError("Установка сценария требует кампанию без сцен, NPC и активного боя")
    candidate = deepcopy(data)
    candidate["scenario"] = deepcopy(definition)
    candidate["scenario_progress"] = dict(visited=[], completed=[], finished=False, outcomes={},
                                          encounter=None, quests={key: row["status"]
                                                                  for key, row in definition["quests"].items()})
    candidate["scenes"], candidate["active_scene_id"] = [], ""
    _projection(candidate, definition)
    _activate(candidate, definition["initial_scene_id"])
    _publish(data, candidate)


def revise_scenario(data, identity, definition):
    """Publish edits while keeping the running fight's units, coordinates and reward."""
    _gm(identity)
    old = _definition(data)
    _validate_definition(definition, ready=True)
    if old["id"] != definition["id"]:
        raise ValueError("ID установленного сценария нельзя заменить")
    candidate = deepcopy(data)
    candidate["scenario"] = deepcopy(definition)
    progress = candidate["scenario_progress"]
    progress["quests"] = {key: progress["quests"].get(key, quest["status"])
                          for key, quest in definition["quests"].items()}
    _projection(candidate, definition)
    active = data["active_scene_id"]
    if not candidate["combat_active"] and active in definition["scenes"]:
        previous, current = old["scenes"][active], definition["scenes"][active]
        old_map = old["maps"].get(previous["map_id"])
        new_map = definition["maps"].get(current["map_id"])
        if old_map != new_map or any(previous[key] != current[key] for key in ("map_id", "positions", "opponents")):
            _configure_scene_map(candidate, current)
    _publish(data, candidate)


def set_quest_status(data, identity, quest_id, status, override=False):
    _gm(identity)
    _definition(data)
    progress = data["scenario_progress"]
    if not _valid_id(quest_id) or quest_id not in progress["quests"] or status not in STATUSES or progress["finished"]:
        raise ValueError("Некорректное изменение квеста")
    old_status = progress["quests"][quest_id]
    if quest_id in data.get("world", {}).get("quests", {}):
        raise ValueError("Цели и исход этого квеста управляются в разделе «Квесты мира»")
    if "economy" not in data:
        progress["quests"][quest_id] = status
        if status == "Выполнен" and old_status != status and "world" in data:
            from kalista_world import log_auto

            log_auto(data, "quest", data["scenario"]["quests"][quest_id]["name"], quests=[quest_id])
        return
    from kalista_economy import scenario_allowed, scenario_rewards

    if not override and not scenario_allowed(data, "quest", quest_id):
        raise ValueError("Требуется репутация для квеста")
    candidate = deepcopy(data)
    candidate["scenario_progress"]["quests"][quest_id] = status
    if status == "Выполнен":
        scenario_rewards(candidate, identity, "quest", quest_id)
        if old_status != status and "world" in candidate:
            from kalista_world import log_auto

            log_auto(candidate, "quest", candidate["scenario"]["quests"][quest_id]["name"], quests=[quest_id])
    _publish(data, candidate)


def transition_options(data, identity, override=False):
    _gm(identity)
    scene = _definition(data)["scenes"][data["active_scene_id"]]
    progress = data["scenario_progress"]
    result = []
    for rule in scene["transitions"]:
        reasons = []
        if data["combat_active"]:
            reasons.append("Идёт бой")
        if progress["finished"]:
            reasons.append("Сценарий завершён")
        if rule["to"] in progress["completed"]:
            reasons.append("Целевая сцена уже завершена")
        if rule.get("victory") and progress["outcomes"].get(scene["id"]) != "victory":
            reasons.append("Нужна победа в столкновении")
        if "quest" in rule and progress["quests"][rule["quest"]] != rule["status"]:
            quest = data["scenario"]["quests"][rule["quest"]]
            reasons.append(f'Квест «{quest["name"]}» должен иметь статус «{rule["status"]}»')
        if "economy" in data and not override:
            from kalista_economy import scenario_allowed

            if not scenario_allowed(data, "transition", scene["id"], rule["to"]):
                reasons.append("Требуется репутация для перехода")
        if "world" in data and not override:
            from kalista_world import route_allowed

            if not route_allowed(data, scene["id"], rule["to"]):
                reasons.append("Не выполнены условия мира")
        result.append((rule["to"], reasons))
    return result


def available_transitions(data, identity, override=False):
    return [target for target, reasons in transition_options(data, identity, override) if not reasons]


def public_quests(data, character=None, *, all_open=False):
    if "scenario" not in data:
        return []
    definition = data["scenario"]
    scene = definition["scenes"][data["active_scene_id"]]
    status = data["scenario_progress"]["quests"]
    scoped = (dict.fromkeys(key for ident in data["scenario_progress"]["visited"]
                            for key in definition["scenes"][ident]["quest_ids"]) if all_open else scene["quest_ids"])
    keys = [key for key in scoped if definition["quests"][key].get("visible", True)
            and (not all_open or status[key] in {"Активен", "Выполнен", "Провален"})]
    if "economy" in data:
        from kalista_economy import scenario_links, allows

        keys = [key for key in keys if all(allows(data, character, row.get("gate"))
                                           for _, row in scenario_links(data, "quest", key))]
    if "world" in data:
        from kalista_world import quest_public, public_goals

        return [dict(name=definition["quests"][key]["name"], desc=definition["quests"][key]["desc"],
                     status=status[key], goals=public_goals(data, key)) for key in keys
                if quest_public(data, key, character)]
    return [dict(name=definition["quests"][key]["name"], desc=definition["quests"][key]["desc"],
                 status=status[key]) for key in keys]


def _queue_rewards(data, scene, rewards):
    if not rewards:
        return
    ident = f'scenario:{data["scenario"]["id"]}:{scene["id"]}'
    batches = data.setdefault("loot_batches", [])
    if any(batch["battle_id"] == ident for batch in batches):
        return
    rows = []
    for index, reward in enumerate(rewards):
        key = uuid5(NAMESPACE_URL, f"{ident}:{index}").hex
        item = {"rarity": "Обычный", "use": None, **deepcopy(reward)}
        item["id"] = key
        rows.append(dict(id=key, enemy=scene["name"], item=item, recipient="", discarded=False))
    batches.append(dict(battle_id=ident, items=rows))


def _queue_item_loot(data, scene_id):
    if "item_loot" in data:
        from kalista_item_loot import queue_reward, scene_key

        key = scene_key(data["scenario"]["id"], scene_id)
        queue_reward(data, "scenes", key, key)


def _complete_scene(data, identity):
    scene = data["scenario"]["scenes"][data["active_scene_id"]]
    progress = data["scenario_progress"]
    if not scene["opponents"]:
        _queue_rewards(data, scene, scene["rewards"])
        _queue_item_loot(data, scene["id"])
    if scene["id"] not in progress["completed"]:
        progress["completed"].append(scene["id"])
        if "economy" in data:
            from kalista_economy import scenario_rewards

            scenario_rewards(data, identity, "scene", scene["id"])


def transition(data, identity, scene_id, override=False):
    if scene_id not in available_transitions(data, identity, override):
        raise ValueError("Переход недоступен")
    candidate = deepcopy(data)
    _complete_scene(candidate, identity)
    if "economy" in candidate:
        from kalista_economy import scenario_rewards

        scenario_rewards(candidate, identity, "transition", candidate["active_scene_id"], scene_id)
    _activate(candidate, scene_id)
    _publish(data, candidate)


def finish_scenario(data, identity):
    _gm(identity)
    scene = _definition(data)["scenes"][data["active_scene_id"]]
    progress = data["scenario_progress"]
    if (data["combat_active"] or progress["finished"] or scene["transitions"]
            or scene["opponents"] and progress["outcomes"].get(scene["id"]) != "victory"):
        raise ValueError("Сценарий пока нельзя завершить")
    candidate = deepcopy(data)
    _complete_scene(candidate, identity)
    candidate["scenario_progress"]["finished"] = True
    if "world" in candidate:
        from kalista_world import log_auto

        log_auto(candidate, "scenario", candidate["scenario"]["name"], "Сценарий завершён")
    _publish(data, candidate)


def _place_opponents(candidate, definition, scene):
    enemy_ids = []
    positions = {}
    known_ids = {enemy["id"] for key in ("enemies", "defeated_enemies") for enemy in candidate.get(key, [])}
    next_id = max(candidate["next_enemy_id"], max(known_ids, default=0) + 1)
    for placement in scene["opponents"]:
        record = definition["enemies"][placement["template"]]
        if "catalog_template" in record:
            from kalista_enemy_templates import _spawn

            candidate["next_enemy_id"] = next_id
            candidate.setdefault("positions", {}).update(positions)
            token = _spawn(candidate, record["catalog_template"], level=placement.get("level"),
                           position=placement.get("position"))
            identifier = int(token.split(":")[1])
            unit = candidate["enemies"][-1]
            unit["scenario_scene_id"] = scene["id"]
            if "loot_table" in placement:
                unit["enemy_template_state"]["reward"]["loot_table"] = placement["loot_table"]
            enemy_ids.append(identifier)
            if "item_loot" in candidate:
                from kalista_item_loot import bind_spawn

                bind_spawn(candidate, definition["id"], placement["template"], identifier)
            next_id = candidate["next_enemy_id"]
            continue
        enemy = deepcopy(record)
        enemy.update(id=next_id, effects=[], dots=[], side="Враг", scenario_scene_id=scene["id"])
        candidate["enemies"].append(enemy)
        if "item_loot" in candidate:
            from kalista_item_loot import bind_spawn

            bind_spawn(candidate, definition["id"], placement["template"], next_id)
        enemy_ids.append(next_id)
        if "position" in placement:
            positions[f"enemy:{next_id}"] = point(placement["position"])
        next_id += 1
    candidate["next_enemy_id"] = next_id
    ensure_positions(candidate)
    candidate["positions"].update(positions)
    return enemy_ids


def preview_scene(data, identity, definition, scene_id):
    scene = get_scene(definition, identity, scene_id)
    candidate = deepcopy(data)
    candidate.update(scenario=deepcopy(definition), active_scene_id=scene_id, combat_active=False,
                     enemies=[], turn_order=[], current_turn=0)
    _configure_scene_map(candidate, scene)
    ids = _place_opponents(candidate, definition, scene)
    return candidate, [f"enemy:{key}" for key in ids]



from kalista_ability_runtime import atomic as ability_operation


@ability_operation
def start_encounter(data, identity):
    _gm(identity)
    definition = _definition(data)
    scene = definition["scenes"][data["active_scene_id"]]
    progress = data["scenario_progress"]
    if (data["combat_active"] or progress["finished"] or scene["id"] in progress["outcomes"]
            or not scene["opponents"]):
        raise ValueError("Столкновение недоступно")
    if any(enemy["hp"] > 0 and enemy.get("side", "Враг") == "Враг" for enemy in data["enemies"]):
        raise ValueError("Перед столкновением освободи поле от других противников")
    candidate = deepcopy(data)
    enemy_ids = _place_opponents(candidate, definition, scene)
    engine.validate_action_state(candidate)
    messages = engine._start_combat(candidate, encounter=dict(
        scene=scene["id"], enemy_ids=enemy_ids,
        reward_scene=dict(id=scene["id"], name=scene["name"]), rewards=deepcopy(scene["rewards"]),
    ))
    _publish(data, candidate)
    return messages


def add_scene_npc(data, identity, npc_id, *, position=None):
    """Use a registered sheet or the engine's existing NPC battle instance."""
    _gm(identity)
    definition = _definition(data)
    scene = definition["scenes"][data["active_scene_id"]]
    if not data["combat_active"] or npc_id not in scene["npc_ids"]:
        raise ValueError("Этот NPC недоступен в текущем столкновении")
    npc = definition["npcs"][npc_id]
    candidate = deepcopy(data)
    if npc.get("character_id"):
        token = next(token for token, key in character_bindings(candidate).items() if key == npc["character_id"])
    else:
        token = engine.add_npc_to_battle(candidate, npc_id)
        fighter = engine.participant(candidate, token)
        fighter["scenario_scene_id"] = scene["id"]
        if fighter["side"] == "Враг" and fighter["hp"] > 0:
            candidate["scenario_progress"]["encounter"]["enemy_ids"].append(fighter["id"])
    ensure_positions(candidate)
    if position is not None:
        candidate["positions"][token] = point(position)
        candidate["map_revision"] += 1
        engine.invalidate_player_requests(candidate, "Расстановка изменилась")
    _publish(data, candidate)
    return token


def encounter_result(data):
    """Called by the standard battle end before defeated enemies are archived."""
    progress = data.get("scenario_progress")
    if not progress or not progress["encounter"]:
        return
    encounter = progress["encounter"]
    if not data["combat_active"] or data["battle_rewards"]["id"] != encounter["battle_id"]:
        raise ValueError("Обнаружена устаревшая привязка встречи")
    defeated = {enemy["id"] for enemy in data["enemies"] if enemy["hp"] == 0}
    won = set(encounter["enemy_ids"]) <= defeated
    progress["outcomes"][encounter["scene"]] = "victory" if won else "ended"
    progress["encounter"] = None
    if won:
        _queue_rewards(data, encounter["reward_scene"], encounter["rewards"])
        _queue_item_loot(data, encounter["scene"])


def apply_scenario_operation(path, identity, expected_revision, operation, *args):
    """Commit an authorized operation against the current campaign revision."""
    from kalista_storage import StaleState, read_state, write_state

    _gm(identity)
    data, current_revision = read_state(path)
    if current_revision != expected_revision:
        raise StaleState("Сценарий изменился")
    if data is None and operation is not install_scenario:
        raise ValueError("Кампания не найдена")
    candidate = engine.migrate_save(data if data is not None else engine.DEFAULT)
    result = operation(candidate, identity, *args)
    new_revision = write_state(path, candidate, expected_revision, engine.migrate_save)
    return result, new_revision
