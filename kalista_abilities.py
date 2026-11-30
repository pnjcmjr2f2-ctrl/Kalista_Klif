"""Schema-34 extension for declarative abilities. Combat execution belongs to 7Б."""

from copy import deepcopy
import math
import re
from uuid import uuid4

from kalista_auth import Identity
from kalista_characters import get_mutable_character
from kalista_progression import MAX_LEVEL, xp_needed

COMPONENT = "custom_abilities"
OWNER_STATE = "custom_ability_state"
VERSION = 1
_NO_OWNER = object()

TRIGGERS = frozenset({
    "manual", "combat_start", "combat_end", "turn_start", "turn_end", "round_end",
    "attack_attempt", "hit", "miss", "critical_hit", "dodge", "damage_dealt",
    "damage_received", "spell_cast", "resource_spent", "resource_restored",
    "hp_changed", "death", "rest", "action_resolved",
})
EVENT_ORIGINS = frozenset({"manual", "attack", "spell", "item", "status", "ability", "counterattack", "system", "phase"})
ATTACK_TYPES = frozenset({"melee", "ranged", "spell"})
ACTORS = frozenset({"owner", "source", "target"})
TARGETS = ACTORS | {"selected", "allies", "enemies"}
SCOPES = ("turn", "round", "combat", "rest", "lifetime")
ABILITY_FIELDS = {
    "name", "description", "activation", "trigger", "conditions", "targets", "chance",
    "effects", "costs", "cooldown", "charges", "limits", "enabled",
}
COMPARISONS = {"eq", "ne", "lt", "le", "gt", "ge"}
STATS = {"strength", "endurance", "agility", "wisdom", "intelligence", "charisma",
         "armor", "attack", "spell_power", "initiative"}
SUPPORTED_STATS = {"armor": "Броня", "attack": "Атака оружием", "spell_power": "Сила заклинаний (п. п.)"}

TEMPORARY = {"resource_max", "shield", "status", "stat_modifier", "outgoing_multiplier",
             "incoming_multiplier", "resistance_modifier", "ignore_defense"}
OPERATIONS = {
    "damage": {"value", "damage_type"},
    "heal": {"value"},
    "shield": {"value"},
    "resource_change": {"value", "resource"},
    "resource_max": {"value", "resource"},
    "status": {"status", "value"},
    "remove_status": {"status"},
    "stat_modifier": {"stat", "value"},
    "outgoing_multiplier": {"value"},
    "incoming_multiplier": {"value"},
    "resistance_modifier": {"element", "value"},
    "ignore_defense": {"value"},
    "counterattack": {"value", "damage_type"},
}


def _object(value, required, path, optional=()):
    if not isinstance(value, dict) or set(required) - value.keys() or value.keys() - set(required) - set(optional):
        raise ValueError(f"{path}: неверный набор полей")


def _choice(value, choices, path):
    if not isinstance(value, str) or value not in choices:
        raise ValueError(f"{path}: недопустимое значение")


def _boolean(value, path):
    if type(value) is not bool:
        raise ValueError(f"{path}: требуется булево значение")


def _text(value, path, *, required=False):
    if not isinstance(value, str) or len(value) > 5000 or (required and not value.strip()):
        raise ValueError(f"{path}: недопустимый текст")


def _id(value, path):
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9:_-]{0,127}", value):
        raise ValueError(f"{path}: неверный ID")


def _number(value, path, minimum=-1e12, maximum=1e12):
    if type(value) not in (int, float) or not minimum <= value <= maximum:
        raise ValueError(f"{path}: число вне диапазона {minimum}…{maximum}")


def _integer(value, path, minimum=0, maximum=10**12):
    if type(value) is not int or not minimum <= value <= maximum:
        raise ValueError(f"{path}: целое число вне диапазона {minimum}…{maximum}")


def _sequence(value, path, *, nonempty=False):
    if not isinstance(value, list) or (nonempty and not value):
        raise ValueError(f"{path}: требуется список")


def _mapping(value, path):
    if not isinstance(value, dict):
        raise ValueError(f"{path}: требуется объект")
    for key in value:
        _id(key, path)
    return value


def _reference(value, records, path):
    _id(value, path)
    if value not in records:
        raise ValueError(f"{path}: неизвестная ссылка {value}")


def _thresholds(steps, path):
    _sequence(steps, path, nonempty=True)
    previous = 0
    for step in steps:
        _object(step, {"level", "value"}, path)
        _integer(step["level"], path, previous + 1, MAX_LEVEL)
        _number(step["value"], path)
        previous = step["level"]


def _scaling(rule):
    fields = {"fixed": set(), "linear": {"rate"}, "percent": {"rate"},
              "step": {"rate", "levels"}, "threshold": {"thresholds"}}
    if not isinstance(rule, dict):
        raise ValueError("Масштабирование: требуется объект")
    mode = rule.get("mode")
    _choice(mode, fields, "Режим масштабирования")
    _object(rule, {"mode"} | fields[mode], "Масштабирование", {"min", "max"})
    if "rate" in rule:
        _number(rule["rate"], "Шаг масштабирования")
    if "levels" in rule:
        _integer(rule["levels"], "Интервал уровней", 1, MAX_LEVEL)
    if mode == "threshold":
        _thresholds(rule["thresholds"], "Пороги масштабирования")
    for key in ("min", "max"):
        if key in rule:
            _number(rule[key], f"Граница {key}")
    if rule.get("min", -math.inf) > rule.get("max", math.inf):
        raise ValueError("Перепутаны границы масштабирования")


def preview_value(base, level, rule=None, *, override=None):
    """Calculate from the original base. A manual override still respects the bounds."""
    xp_needed(level)
    _number(base, "Исходное значение")
    if override is not None:
        _number(override, "Ручное значение")
    if rule is None:
        return base if override is None else override
    _scaling(rule)
    mode = rule["mode"]
    growth = level - 1
    value = base
    if override is not None:
        value = override
    elif mode == "linear":
        value += growth * rule["rate"]
    elif mode == "percent":
        value += base * growth * rule["rate"] / 100
    elif mode == "step":
        value += (growth // rule["levels"]) * rule["rate"]
    elif mode == "threshold":
        for step in rule["thresholds"]:
            if step["level"] > level:
                break
            value = step["value"]
    return min(rule.get("max", math.inf), max(rule.get("min", -math.inf), value))


def _conditions(node, abilities, resources, depth=0):
    from kalista_engine import DAMAGE_TYPES, EFFECT_KINDS, ELEMENTS

    if depth >= 16 or not isinstance(node, dict):
        raise ValueError("Некорректное или слишком глубоко вложенное условие")
    if node.keys() in ({"all"}, {"any"}):
        children = next(iter(node.values()))
        _sequence(children, "Группа условий", nonempty=True)
        for child in children:
            _conditions(child, abilities, resources, depth + 1)
        return
    field = node.get("field")
    actor_numbers = {"hp", "hp_max", "hp_percent", "level", "resource", "uses"}
    actor_flags = {"has_status", "has_ability"}
    event_fields = {"attack_type", "damage_type", "element", "distance", "origin"}
    _choice(field, actor_numbers | actor_flags | event_fields, "Поле условия")
    keys = {"field", "op", "value"}
    if field not in event_fields:
        keys.add("actor")
    if field in {"resource", "uses", "has_status", "has_ability"}:
        keys.add("ref")
    if field == "uses":
        keys.add("scope")
    _object(node, keys, "Условие")
    if "actor" in node:
        _choice(node["actor"], ACTORS, "Участник условия")
    value = node["value"]
    if field in actor_flags or (field in event_fields and field != "distance"):
        _choice(node["op"], {"eq", "ne"}, "Сравнение условия")
    else:
        _choice(node["op"], COMPARISONS, "Сравнение условия")
    if field in actor_flags:
        _boolean(value, field)
    elif field in {"hp", "hp_max", "uses", "resource"}:
        _integer(value, field)
    elif field == "level":
        _integer(value, field, 1, MAX_LEVEL)
    elif field in {"hp_percent", "distance"}:
        _number(value, field, 0, 100 if field == "hp_percent" else 1e12)
    else:
        _choice(value, {"attack_type": ATTACK_TYPES, "damage_type": DAMAGE_TYPES,
                        "element": ELEMENTS, "origin": EVENT_ORIGINS}[field], field)
    if field == "resource":
        _reference(node["ref"], resources, "Ресурс условия")
    elif field in {"uses", "has_ability"}:
        _reference(node["ref"], abilities, "Способность условия")
    elif field == "has_status":
        _choice(node["ref"], EFFECT_KINDS, "Статус условия")
    if field == "uses":
        _choice(node["scope"], SCOPES, "Период счётчика")


def _duration(record, abilities, resources):
    fields = {"personal_turns": {"count"}, "rounds": {"count"}, "until_event": {"event", "actor"},
              "once": set(), "permanent": set()}
    if not isinstance(record, dict):
        raise ValueError("Длительность: требуется объект")
    unit = record.get("unit")
    _choice(unit, fields, "Длительность")
    _object(record, {"unit"} | fields[unit], "Длительность",
            {"conditions", "keep_after_combat", "end_on_rest"} if unit == "until_event" else ())
    for flag in ("keep_after_combat", "end_on_rest"):
        if flag in record:
            _boolean(record[flag], flag)
    if "count" in record:
        _integer(record["count"], "Длительность", 1)
    if unit == "until_event":
        _choice(record["event"], TRIGGERS, "Событие окончания")
        _choice(record["actor"], ACTORS, "Участник события окончания")
        if "conditions" in record:
            _conditions(record["conditions"], abilities, resources)


def _effect(effect, abilities, resources):
    from kalista_engine import DAMAGE_TYPES, EFFECT_KINDS, ELEMENTS

    if not isinstance(effect, dict):
        raise ValueError("Эффект: требуется объект")
    kind = effect.get("kind")
    _choice(kind, OPERATIONS, "Операция эффекта")
    fields = OPERATIONS[kind]
    optional = {"target"}
    if kind in TEMPORARY:
        optional |= {"duration", "stacking"}
    if "value" in fields:
        optional.add("scaling")
    if kind == "status":
        optional.add("element")
    options = {"ignore_defense": {"element", "conditions"},
               "counterattack": {"weapon"}, "damage": {"attack_type"}, "resource_change": {"clamp"}}
    optional |= options.get(kind, set())
    _object(effect, {"id", "kind"} | fields, "Эффект", optional)
    _id(effect["id"], "Эффект")
    if "target" in effect:
        _choice(effect["target"], TARGETS, "Цель эффекта")
    elements = DAMAGE_TYPES if kind == "status" and effect["status"] == "dot" else ELEMENTS
    if "element" in effect and kind == "status" and effect["status"] not in {"dot", "resist"}:
        raise ValueError("Стихия применима к периодическому урону и сопротивлению")
    for key, choices in (("damage_type", DAMAGE_TYPES), ("element", elements),
                         ("stat", STATS), ("status", EFFECT_KINDS)):
        if key in effect:
            _choice(effect[key], choices, key)
    if "conditions" in effect:
        _conditions(effect["conditions"], abilities, resources)
    if "attack_type" in effect:
        _choice(effect["attack_type"], {"spell"}, "Тип действия урона")
    for flag in ("weapon", "clamp"):
        if flag in effect:
            _boolean(effect[flag], flag)
    if effect.get("weapon") and (effect["damage_type"] != "Физический" or
                                  effect["value"] != 0 or "scaling" in effect):
        raise ValueError("Урон ответа оружием берётся из атаки персонажа")
    if "resource" in fields:
        _reference(effect["resource"], resources, "Ресурс эффекта")
    if "value" in fields:
        rule = effect.get("scaling")
        if "scaling" in effect:
            _scaling(rule)
        _effect_value(effect, effect["value"])
        # Extremes of the built-in growth rules occur at endpoints or thresholds.
        levels = [1, MAX_LEVEL] + [row["level"] for row in (rule or {}).get("thresholds", [])]
        for level in levels:
            _effect_value(effect, preview_value(effect["value"], level, rule))
    if "duration" in effect:
        _duration(effect["duration"], abilities, resources)
    if "stacking" in effect:
        stack = effect["stacking"]
        _object(stack, {"mode", "limit"}, "Стаки")
        _choice(stack["mode"], {"refresh", "stack"}, "Стаки")
        _integer(stack["limit"], "Число стаков", 1, 1 if stack["mode"] == "refresh" else 100)


def _effect_value(effect, value):
    kind = effect["kind"]
    signed = kind in {"resource_change", "resource_max", "stat_modifier", "resistance_modifier"} or (
        kind == "status" and effect["status"] in {"armor", "resist"}
    )
    percentage = kind == "ignore_defense" or (
        kind == "status" and effect["status"] in {"chill", "slow", "armor_break", "blind"}
    )
    _number(value, kind, -1e12 if signed else 0, 100 if percentage else 1e12)


def _ability(record, abilities, resources):
    _object(record, ABILITY_FIELDS, "Способность", {"trigger_actor", "reaction_timing", "counts_action", "metadata"})
    if "metadata" in record:
        from kalista_enemy_templates import validate_metadata

        validate_metadata(record["metadata"])
    if "counts_action" in record:
        _boolean(record["counts_action"], "Расход действия")
        if record["activation"] != "active":
            raise ValueError("Расход действия задаётся только для активной способности")
    if "reaction_timing" in record and (record["trigger"] != "attack_attempt"
            or record["activation"] != "reactive" or record["reaction_timing"] != "after_attack"):
        raise ValueError("Отложенная реакция доступна для попытки атаки")
    _text(record["name"], "Название способности", required=True)
    _text(record["description"], "Описание способности")
    _choice(record["activation"], {"active", "passive", "reactive"}, "Активация")
    _choice(record["trigger"], TRIGGERS, "Триггер")
    if "trigger_actor" in record:
        _choice(record["trigger_actor"], {"source", "target", "any"}, "Роль владельца в событии")
    if (record["activation"] == "active") != (record["trigger"] == "manual"):
        raise ValueError("Ручная активация предназначена для активной способности")
    if record["conditions"] is not None:
        _conditions(record["conditions"], abilities, resources)
    _sequence(record["targets"], "Цели", nonempty=True)
    for target in record["targets"]:
        _choice(target, TARGETS, "Цель способности")
    _sequence(record["effects"], "Эффекты", nonempty=True)
    ids = set()
    for effect in record["effects"]:
        _effect(effect, abilities, resources)
        if effect["id"] in ids:
            raise ValueError("Повторяющийся ID эффекта")
        ids.add(effect["id"])
    for key, value in _mapping(record["costs"], "Стоимость").items():
        _reference(key, resources, "Ресурс стоимости")
        _integer(value, "Стоимость", 1)
    _integer(record["cooldown"], "Перезарядка")
    _integer(record["charges"], "Заряды")
    _object(record["limits"], set(), "Лимиты применений", SCOPES)
    for value in record["limits"].values():
        _integer(value, "Лимит применений", 1)
    _number(record["chance"], "Вероятность", 0, 1)
    _boolean(record["enabled"], "Состояние определения")


def _resource(record):
    _object(record, {"name", "description", "maximum", "initial", "restore", "reset"}, "Ресурс",
            {"maximum_scaling"})
    _text(record["name"], "Название ресурса", required=True)
    _text(record["description"], "Описание ресурса")
    _integer(record["maximum"], "Максимум ресурса")
    _integer(record["initial"], "Начальное значение", 0, record["maximum"])
    if "maximum_scaling" in record:
        rule = record["maximum_scaling"]
        _scaling(rule)
        for level in [1, MAX_LEVEL] + [item["level"] for item in rule.get("thresholds", [])]:
            _integer(resource_maximum(record, {}, level), "Масштабируемый максимум", record["initial"])
    for field in ("restore", "reset"):
        if not isinstance(record[field], dict):
            raise ValueError(f"Правила ресурса {field}: требуется объект")
        for event, value in record[field].items():
            _choice(event, TRIGGERS - {"resource_spent", "resource_restored"}, "Событие ресурса")
            if field == "restore":
                _integer(value, "Восстановление ресурса", 1)
            else:
                _choice(value, {"empty", "initial", "maximum"}, "Сброс ресурса")
    if record["restore"].keys() & record["reset"].keys():
        raise ValueError("Восстановление и сброс ресурса используют одно событие")


def validate_event_context(event):
    """Check an event envelope for a future dispatcher. IDs can be battle tokens."""
    from kalista_engine import DAMAGE_TYPES, ELEMENTS

    _object(event, {"trigger", "origin"}, "Контекст события", {
        "source", "target", "damage_type", "element", "attack_type", "distance",
        "ability_id", "parent_event_id", "event_id", "resource_id", "amount",
        "hp_before", "hp_after", "hp_lost", "absorbed", "chain_id", "owner", "selected",
        "elements", "split_spell",
    })
    _choice(event["trigger"], TRIGGERS, "Событие")
    _choice(event["origin"], EVENT_ORIGINS, "Происхождение события")
    for key in ("source", "target", "ability_id", "parent_event_id", "event_id", "resource_id", "chain_id", "owner", "selected"):
        if key in event:
            _id(event[key], key)
    for key, choices in (("damage_type", DAMAGE_TYPES), ("element", ELEMENTS), ("attack_type", ATTACK_TYPES)):
        if key in event:
            _choice(event[key], choices, key)
    if "elements" in event:
        _sequence(event["elements"], "Стихии")
        for element in event["elements"]:
            _choice(element, DAMAGE_TYPES, "Стихия компонента")
    if "split_spell" in event:
        _boolean(event["split_spell"], "Раздельная защита заклинания")
    if "distance" in event:
        _number(event["distance"], "Дистанция", 0)
    for key in ("amount", "hp_before", "hp_after", "hp_lost", "absorbed"):
        if key in event:
            _integer(event[key], key)
    if "hp_lost" in event and {"hp_before", "hp_after"} <= event.keys():
        if event["hp_lost"] != max(0, event["hp_before"] - event["hp_after"]):
            raise ValueError("Фактическая потеря HP расходится с изменением HP")


def resource_maximum(definition, balance, level):
    if "maximum" in balance:
        return balance["maximum"]
    return round(preview_value(definition["maximum"], level, definition.get("maximum_scaling")))


def effective_resource_maximum(definition, balance, level, actor, key):
    base = resource_maximum(definition, balance, level)
    delta = sum(row["value"] for row in actor.get("active_ability_effects", ())
                if row["kind"] == "resource_max" and row["resource"] == key)
    return max(0, min(10**12, round(base + delta)))


def _validate_owner(state, abilities, resources, level, actor):
    _object(state, {"abilities", "resources"}, "Состояние способностей")
    for key, record in _mapping(state["abilities"], "Назначения").items():
        _reference(key, abilities, "Назначенная способность")
        definition = abilities[key]
        _object(record, {"enabled", "cooldown_left", "charges_left", "uses", "overrides"},
                "Состояние способности")
        _boolean(record["enabled"], "Включение у владельца")
        _integer(record["cooldown_left"], "Остаток перезарядки")
        _integer(record["charges_left"], "Остаток зарядов", 0, definition["charges"])
        _object(record["uses"], set(SCOPES), "Счётчики применения")
        for value in record["uses"].values():
            _integer(value, "Счётчик применения")
        effects = {effect["id"]: effect for effect in definition["effects"] if "value" in effect and not effect.get("weapon")}
        for ident, value in _mapping(record["overrides"], "Переопределения эффектов").items():
            _reference(ident, effects, "Переопределяемый эффект")
            _effect_value(effects[ident], value)
    for key, record in _mapping(state["resources"], "Запасы").items():
        _reference(key, resources, "Назначенный ресурс")
        _object(record, {"current"}, "Запас ресурса", {"maximum"})
        maximum = resource_maximum(resources[key], record, level)
        _integer(maximum, "Максимум владельца", resources[key]["initial"])
        _integer(record["current"], "Запас владельца", 0,
                 effective_resource_maximum(resources[key], record, level, actor, key))


def validate_custom_abilities(data):
    """Validate the optional component and all owner records without normalizing."""
    characters = data.get("characters", {})
    owners = [actor for actor in characters.values() if OWNER_STATE in actor]
    if OWNER_STATE in data or any(COMPONENT in actor for actor in characters.values()):
        raise ValueError("Определения и запасы способностей размещены на неверном уровне")
    if COMPONENT not in data:
        if owners:
            raise ValueError("Состояние владельца без компонента способностей")
        return
    if data.get("schema_version") != 34:
        raise ValueError("Пользовательские способности требуют сохранение схемы 34")
    component = data[COMPONENT]
    _object(component, {"version", "abilities", "resources"}, "Компонент способностей")
    _integer(component["version"], "Версия компонента", VERSION, VERSION)
    abilities = _mapping(component["abilities"], "Каталог способностей")
    resources = _mapping(component["resources"], "Каталог ресурсов")
    for key, record in resources.items():
        try:
            _resource(record)
        except ValueError as exc:
            raise ValueError(f"Ресурс {key}: {exc}") from exc
    for key, record in abilities.items():
        try:
            _ability(record, abilities, resources)
        except ValueError as exc:
            raise ValueError(f"Способность {key}: {exc}") from exc
    for actor in owners:
        level = (actor.get("sheet_profile") or actor).get("level", 1)
        _validate_owner(actor[OWNER_STATE], abilities, resources, level, actor)


def _gm(identity):
    if not isinstance(identity, Identity) or identity.role != "gm" or identity.controller_id != "gm":
        raise ValueError("Управление пользовательскими способностями доступно ведущему")


def _catalog(data):
    return data.get(COMPONENT, {"version": VERSION, "abilities": {}, "resources": {}})


def _edit(data, identity, operation, character_id=_NO_OWNER, *, campaign_id=None):
    _gm(identity)
    if data.get("schema_version") != 34 or data.get("combat_active"):
        raise ValueError("Управление способностями доступно вне боя в схеме 34")
    validate_custom_abilities(data)
    component = deepcopy(_catalog(data))
    candidate = {**data, COMPONENT: component}
    owner = None
    if character_id is not _NO_OWNER:
        if not isinstance(character_id, str):
            raise ValueError("Неверный ID персонажа")
        actor = get_mutable_character(data, character_id, state_campaign_id=campaign_id,
                                      active_campaign_id=campaign_id)
        owner = deepcopy(actor.get(OWNER_STATE, {"abilities": {}, "resources": {}}))
        candidate["characters"] = {**data["characters"], character_id: {**actor, OWNER_STATE: owner}}
    result = operation(component, owner)
    validate_custom_abilities(candidate)
    if "custom_items" in candidate:
        from kalista_items import validate_items

        validate_items(candidate)
    data[COMPONENT] = component
    if owner is not None:
        actor[OWNER_STATE] = owner
    return result


def _put(data, identity, collection, ident, record, update):
    _id(ident, collection)

    def change(component, _):
        definitions = component[collection]
        if (ident in definitions) != update:
            raise ValueError(f"ID уже существует или запись не найдена: {ident}")
        definitions[ident] = deepcopy(record)

    _edit(data, identity, change)
    return ident


def put_ability(data, identity, record, *, ability_id=None, update=False):
    """Create or replace a definition, preserving each compatible owner record."""
    if update and ability_id is None:
        raise ValueError("Для изменения нужен ID способности")
    return _put(data, identity, "abilities", uuid4().hex if ability_id is None else ability_id, record, update)


def copy_ability(data, identity, source_id, *, ability_id=None, name=None):
    _id(source_id, "Исходная способность")
    record = list_definitions(data, identity)["abilities"].get(source_id)
    if record is None:
        raise ValueError("Исходная способность не найдена")
    new_id = uuid4().hex if ability_id is None else ability_id
    if name is not None:
        record["name"] = name

    def replace_self(node):
        if node.keys() in ({"all"}, {"any"}):
            for child in next(iter(node.values())):
                replace_self(child)
        elif node.get("field") in {"uses", "has_ability"} and node["ref"] == source_id:
            node["ref"] = new_id

    if record["conditions"] is not None:
        replace_self(record["conditions"])
    for effect in record["effects"]:
        for node in (effect.get("duration", {}).get("conditions"), effect.get("conditions")):
            if node is not None:
                replace_self(node)
    return put_ability(data, identity, record, ability_id=new_id)


def put_resource(data, identity, record, *, resource_id=None, update=False):
    if update and resource_id is None:
        raise ValueError("Для изменения нужен ID ресурса")
    return _put(data, identity, "resources", uuid4().hex if resource_id is None else resource_id, record, update)


def list_definitions(data, identity):
    _gm(identity)
    validate_custom_abilities(data)
    return deepcopy(_catalog(data))


def assign_ability(data, identity, character_id, ability_id, *, campaign_id=None):
    def assign(component, owner):
        _reference(ability_id, component["abilities"], "Способность")
        if ability_id in owner["abilities"]:
            raise ValueError("Способность уже назначена")
        owner["abilities"][ability_id] = dict(enabled=True, cooldown_left=0,
            charges_left=component["abilities"][ability_id]["charges"], uses=dict.fromkeys(SCOPES, 0),
            overrides={})

    _edit(data, identity, assign, character_id, campaign_id=campaign_id)


def assign_abilities(data, identity, character_ids, ability_id, *, campaign_id=None):
    """Assign one definition to a selection atomically using the existing owner operation."""
    _gm(identity)
    if not character_ids or len(set(character_ids)) != len(character_ids):
        raise ValueError("Выберите разных персонажей")
    candidate = deepcopy(data)
    for character_id in character_ids:
        assign_ability(candidate, identity, character_id, ability_id, campaign_id=campaign_id)
    data.update(candidate)


def _assigned(owner, collection, ident):
    _reference(ident, owner[collection], "Назначение персонажа")
    return owner[collection][ident]


def revoke_ability(data, identity, character_id, ability_id, *, campaign_id=None):
    def revoke(_, owner):
        _assigned(owner, "abilities", ability_id)
        del owner["abilities"][ability_id]

    _edit(data, identity, revoke, character_id, campaign_id=campaign_id)


def configure_ability(data, identity, character_id, ability_id, *, enabled=None, overrides=None, campaign_id=None):
    """Set the owner's enabled flag or replace its explicit effect overrides."""
    def configure(_, owner):
        record = _assigned(owner, "abilities", ability_id)
        if enabled is not None:
            record["enabled"] = enabled
        if overrides is not None:
            record["overrides"] = deepcopy(overrides)

    _edit(data, identity, configure, character_id, campaign_id=campaign_id)


def assign_resource(data, identity, character_id, resource_id, *, campaign_id=None):
    def assign(component, owner):
        _reference(resource_id, component["resources"], "Ресурс")
        if resource_id in owner["resources"]:
            raise ValueError("Ресурс уже назначен")
        owner["resources"][resource_id] = {"current": component["resources"][resource_id]["initial"]}

    _edit(data, identity, assign, character_id, campaign_id=campaign_id)


def set_resource(data, identity, character_id, resource_id, *, current=None, maximum=None,
                 use_definition_maximum=False, campaign_id=None):
    """Manually set the balance or choose an owner-specific maximum."""
    def change(_, owner):
        record = _assigned(owner, "resources", resource_id)
        if current is not None:
            record["current"] = current
        if use_definition_maximum:
            if maximum is not None:
                raise ValueError("Укажите один источник максимума")
            record.pop("maximum", None)
        elif maximum is not None:
            record["maximum"] = maximum

    _edit(data, identity, change, character_id, campaign_id=campaign_id)


def _change_resource(data, identity, character_id, resource_id, amount, direction, campaign_id):
    _integer(amount, "Изменение ресурса", 1)

    def change(component, owner):
        record = _assigned(owner, "resources", resource_id)
        updated = record["current"] + direction * amount
        if updated < 0:
            raise ValueError("Недостаточно ресурса")
        from kalista_characters import get_mutable_character

        actor = get_mutable_character(data, character_id, state_campaign_id=campaign_id,
                                      active_campaign_id=campaign_id)
        level = (actor.get("sheet_profile") or actor).get("level", 1)
        if updated > effective_resource_maximum(component["resources"][resource_id], record, level, actor, resource_id):
            raise ValueError("Превышен максимум ресурса")
        record["current"] = updated
        return updated

    return _edit(data, identity, change, character_id, campaign_id=campaign_id)


def gain_resource(data, identity, character_id, resource_id, amount, *, campaign_id=None):
    return _change_resource(data, identity, character_id, resource_id, amount, 1, campaign_id)


def spend_resource(data, identity, character_id, resource_id, amount, *, campaign_id=None):
    return _change_resource(data, identity, character_id, resource_id, amount, -1, campaign_id)


def preview_ability(data, identity, ability_id, level, *, character_id=None, campaign_id=None):
    """Return effect ID to magnitude for any level, with optional owner overrides."""
    component = list_definitions(data, identity)
    _reference(ability_id, component["abilities"], "Способность")
    xp_needed(level)
    overrides = {}
    if character_id is not None:
        actor = get_mutable_character(data, character_id, state_campaign_id=campaign_id,
                                      active_campaign_id=campaign_id)
        overrides = _assigned(actor.get(OWNER_STATE, {"abilities": {}}), "abilities", ability_id)["overrides"]
    return {effect["id"]: preview_value(effect["value"], level, effect.get("scaling"),
                                        override=overrides.get(effect["id"]))
            for effect in component["abilities"][ability_id]["effects"] if "value" in effect}


def write_ability_operation(path, identity, expected_revision, operation, *args, **kwargs):
    """Persist a GM operation on a fresh working copy with the standard revision check."""
    from kalista_engine import DEFAULT, migrate_save, recalc
    from kalista_storage import StaleState, read_state, write_state

    _gm(identity)
    if operation not in (put_ability, copy_ability, put_resource, assign_ability, revoke_ability,
                         configure_ability, assign_resource, set_resource, gain_resource, spend_resource, assign_abilities):
        raise ValueError("Неизвестная операция со способностями")
    saved, revision = read_state(path)
    if revision != expected_revision:
        raise StaleState("Кампания изменилась")
    if saved is None and operation not in (put_ability, put_resource):
        raise ValueError("Кампания не найдена")
    data = migrate_save(DEFAULT if saved is None else saved)
    if saved is None:
        recalc(data)
    result = operation(data, identity, *args, **kwargs)
    return result, write_state(path, data, expected_revision, migrate_save)
