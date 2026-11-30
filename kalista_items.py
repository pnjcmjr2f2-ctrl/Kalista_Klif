"""Versioned campaign item definitions and instances in the standard character sheet."""
from copy import deepcopy
from uuid import uuid4

import kalista_abilities as abilities
from kalista_auth import require_character
from kalista_characters import HERO_ID, character_bindings, equipment_owner, get_mutable_character
from kalista_player_model import BONUSES, EQUIPMENT_SLOTS, ITEM_TYPES, STATS, recalc_player
from kalista_progression import MAX_LEVEL, xp_needed
from kalista_rarity import validate_rarity

CATALOG = "custom_items"
INSTANCE = "custom_item"
SETS = "item_set_states"
DORMANT = "equipment_resources"
VERSION = 1
CATEGORIES = set(ITEM_TYPES) | {"Украшение", "Артефакт", "Сюжетный предмет"}


def _catalog(data):
    return data.get(CATALOG, {"version": VERSION, "templates": {}, "sets": {}})


def _abilities(data):
    return data.get(abilities.COMPONENT, {"abilities": {}, "resources": {}})


HERO_BONUSES = frozenset(BONUSES) - {"Критический урон", "Шанс крита"}


def _hero(actor):
    return "equipment" in actor and "hp_current" in actor


def _level(actor):
    return (actor.get("sheet_profile") or actor)["level"]


def _rows(actor, collection):
    if _hero(actor):
        if collection == "equipment":
            return [*actor["equipment"].values(), *actor.get("equipment_reserve", ())]
        return actor["inventory"]
    return (actor.get("sheet_profile") or actor.get("enemy_catalog_gear") or {}).get(collection, ())


def _sheet(data, character_id, campaign_id=None):
    actor = get_mutable_character(data, character_id, state_campaign_id=campaign_id,
                                  active_campaign_id=campaign_id)
    if not actor.get("sheet_profile") and character_id != HERO_ID:
        raise ValueError("Для пользовательских предметов нужен лист персонажа")
    return actor


def hero_slot(actor, slot):
    mapped = "Оружие 1 (посох)" if slot == "Оружие 1" else slot
    if mapped not in actor["equipment"]:
        raise ValueError(f"Калиста не поддерживает ячейку «{slot}»")
    return mapped


def _hero_compatible(actor, item):
    spec = item[INSTANCE]["snapshot"]
    if spec["slot"]:
        hero_slot(actor, spec["slot"])
    _hero_stats(spec["bonuses"])


def _hero_stats(values):
    unsupported = values.keys() - HERO_BONUSES
    if unsupported:
        raise ValueError("Калиста не поддерживает бонусы: " + ", ".join(sorted(unsupported)))


def _add_instance(actor, item, owner):
    if _hero(actor):
        _hero_compatible(actor, item)
        if "slot" in item:
            from kalista_growth import ensure_growth

            ensure_growth(item, owner, _level(actor))
            actor.setdefault("equipment_reserve", []).append(item)
        else:
            actor["inventory"].append(item)
    else:
        actor["sheet_profile"]["equipment" if "slot" in item else "inventory"].append(item)


def _refresh(data, actor, token):
    if _hero(actor):
        from kalista_engine import recalc

        sync_equipment(data, token)
        recalc(data)
    else:
        recalc_player(actor, owner=equipment_owner(data, token), data=data)


def _outside(data):
    if data.get("schema_version") != 34:
        raise ValueError("Пользовательские предметы требуют схему 34")
    if data.get("combat_active"):
        raise ValueError("Структурные изменения предметов доступны вне боя")


def _refs(values, records, path):
    abilities._sequence(values, path)
    for ident in values:
        abilities._reference(ident, records, path)
    if len(values) != len(set(values)):
        raise ValueError(f"{path}: повторяющиеся ссылки")


def _bonuses(base, scaling):
    abilities._object(base, (), "Характеристики предмета", BONUSES)
    abilities._object(scaling, (), "Рост характеристик", base)
    for key, value in base.items():
        abilities._number(value, key)
        if key in STATS:
            abilities._integer(value, key, -10**12)
        if key in scaling:
            abilities._scaling(scaling[key])


def _bundle(data, record):
    catalog = _abilities(data)
    _refs(record["abilities"], catalog["abilities"], "Способности предмета")
    _refs(record["resources"], catalog["resources"], "Ресурсы предмета")


def _template(data, row):
    abilities._object(row, {"name", "description", "category", "slot", "rarity", "bonuses",
                             "price", "min_level", "stackable", "abilities", "resources",
                             "use_ability", "charges", "scaling"}, "Шаблон предмета", {"metadata"})
    if "metadata" in row:
        from kalista_enemy_templates import validate_metadata

        validate_metadata(row["metadata"])
    abilities._text(row["name"], "Название предмета", required=True)
    abilities._text(row["description"], "Описание предмета")
    abilities._choice(row["category"], CATEGORIES, "Категория предмета")
    abilities._choice(row["slot"], {*EQUIPMENT_SLOTS, ""}, "Ячейка предмета")
    validate_rarity(row)
    abilities._integer(row["price"], "Стоимость предмета")
    abilities._integer(row["min_level"], "Минимальный уровень", 1, MAX_LEVEL)
    abilities._integer(row["charges"], "Заряды предмета")
    abilities._boolean(row["stackable"], "Складывание")
    _bundle(data, row)
    _bonuses(row["bonuses"], row["scaling"])
    if row["slot"]:
        if row["stackable"] or row["use_ability"] is not None or row["charges"]:
            raise ValueError("Экипировка хранится отдельными экземплярами")
    else:
        if row["bonuses"] or row["abilities"] or row["resources"]:
            raise ValueError("Постоянные свойства доступны экипировке")
        if row["charges"] and (row["stackable"] or row["use_ability"] is None):
            raise ValueError("Зарядный расходник хранится отдельным экземпляром")
        if row["use_ability"] is not None:
            definitions = _abilities(data)["abilities"]
            abilities._reference(row["use_ability"], definitions, "Способность расходника")
            if definitions[row["use_ability"]]["activation"] != "active":
                raise ValueError("Расходнику требуется активная способность")


def _set(data, row):
    abilities._object(row, {"name", "parts", "tiers"}, "Комплект", {"description"})
    abilities._text(row.get("description", ""), "Описание комплекта")
    abilities._text(row["name"], "Название комплекта", required=True)
    templates = _catalog(data)["templates"]
    _refs(row["parts"], templates, "Части комплекта")
    if not row["parts"] or any(not templates[key]["slot"] for key in row["parts"]):
        raise ValueError("Комплект состоит из экипируемых шаблонов")
    abilities._sequence(row["tiers"], "Пороги комплекта", nonempty=True)
    previous = 0
    for tier in row["tiers"]:
        abilities._object(tier, {"count","bonuses","scaling","abilities","resources"}, "Бонус комплекта")
        abilities._integer(tier["count"], "Порог комплекта", previous+1, len(row["parts"]))
        _bonuses(tier["bonuses"], tier["scaling"])
        _bundle(data, tier)
        previous = tier["count"]


def _state(data, ids):
    return {key: dict(enabled=True, cooldown_left=0, charges_left=_abilities(data)["abilities"][key]["charges"],
                      uses=dict.fromkeys(abilities.SCOPES, 0), overrides={}) for key in ids}


def _use_ids(record):
    return [record["use_ability"]] if record["use_ability"] is not None else record["abilities"]


def _scale(base, rules, level, overrides):
    values = {}
    for key, original in base.items():
        value = abilities.preview_value(original, level, rules.get(key), override=overrides.get(key))
        values[key] = round(value) if key in STATS else value
    return values


def instance_bonuses(item, effective_bonuses, level):
    if INSTANCE not in item:
        return effective_bonuses
    meta = item[INSTANCE]
    return _scale(effective_bonuses, meta["snapshot"]["scaling"], level, meta["overrides"])


def _equipped(actor):
    rows = actor["equipment"].values() if _hero(actor) else _rows(actor, "equipment")
    for item in rows:
        if INSTANCE in item and item["equipped"] and _level(actor) >= item[INSTANCE]["snapshot"]["min_level"]:
            yield item


def _tiers(data, actor):
    parts = {item[INSTANCE]["template"] for item in _equipped(actor)}
    for ident, definition in _catalog(data)["sets"].items():
        count = len(parts.intersection(definition["parts"]))
        for tier in definition["tiers"]:
            if tier["count"] <= count:
                yield f"{ident}:{tier['count']}", tier


def set_bonuses(data, actor):
    for _, tier in _tiers(data, actor):
        yield _scale(tier["bonuses"], tier["scaling"], _level(actor), {})


def hero_equipment_bonuses(actor, data):
    from kalista_growth import effective_item, ensure_growth

    for item in _equipped(actor):
        level = _level(actor)
        ensure_growth(item, "player", level)
        yield instance_bonuses(item, effective_item(item, level=level)["bonuses"], level)
    if data is not None:
        for bonuses in set_bonuses(data, actor):
            _hero_stats(bonuses)
            yield bonuses


def _active_bundles(data, actor):
    for item in _equipped(actor):
        yield item[INSTANCE]["snapshot"]
    for _, tier in _tiers(data, actor):
        yield tier


def resource_available(data, actor, key):
    return key not in actor.get(DORMANT, ()) or any(
        key in row["resources"] for row in _active_bundles(data, actor))


def ability_sources(data, actor, *, inactive=False):
    """Yield (source, definition, state) for equipment and set thresholds."""
    if CATALOG not in data:
        return
    items = _rows(actor, "equipment") if inactive else _equipped(actor)
    for item in sorted((row for row in items if INSTANCE in row), key=lambda row: row["id"]):
        if INSTANCE in item:
            for ident, state in item[INSTANCE]["states"].items():
                yield f"item:{item['id']}", ident, state
    current = actor.get(SETS, {})
    active_keys = {source: set(tier["abilities"]) for source, tier in _tiers(data, actor)}
    for source in sorted(current if inactive else active_keys):
        for ident, state in current.get(source, {}).items():
            if inactive or ident in active_keys[source]:
                yield f"set:{source}", ident, state


def _sync(data, actor):
    """Initialize each earned balance or source once and retain it while inactive."""
    for source, tier in _tiers(data, actor):
        states = actor.setdefault(SETS, {}).setdefault(source, {})
        for ident, entry in _state(data, tier["abilities"]).items():
            states.setdefault(ident, entry)
    for row in _active_bundles(data, actor):
        for key in row["resources"]:
            definition = _abilities(data)["resources"][key]
            owner = actor.setdefault(abilities.OWNER_STATE, {"abilities": {}, "resources": {}})
            if key not in owner["resources"]:
                owner["resources"][key] = {"current": definition["initial"]}
                actor.setdefault(DORMANT, []).append(key)


def sync_equipment(data, token):
    """Refresh source eligibility and retire only permanent effects of removed sources."""
    from kalista_engine import participant, participants
    from kalista_ability_runtime import TIMED, _remove

    if CATALOG not in data:
        return
    actor = participant(data, token)
    _sync(data, actor)
    active = {(source, ident) for source, ident, _ in ability_sources(data, actor)}
    for target, recipient in participants(data) + [(f"npc:{npc['id']}", npc["combat"]) for npc in data["npcs"]]:
        for row in list(recipient.get(TIMED, ())):
            if (row["owner"] == token and "item_source" in row and row["duration"]["unit"] == "permanent"
                    and row["item_source"].startswith(("item:", "set:"))
                    and (row["item_source"], row["ability"]) not in active):
                _remove(data, target, row, expired=False)
                if row["kind"] == "resource_max":
                    _cap_without_event(data, recipient, row["resource"])


def _cap_without_event(data, actor, resource):
    resource_def = _abilities(data)["resources"][resource]
    balance = actor[abilities.OWNER_STATE]["resources"][resource]
    balance["current"] = min(balance["current"], abilities.effective_resource_maximum(
        resource_def, balance, _level(actor), actor, resource))


def _validate_states(data, states):
    definitions = _abilities(data)
    abilities._validate_owner({"abilities": states, "resources": {}}, definitions["abilities"],
                              definitions["resources"], 1, {})


def validate_items(data):
    if CATALOG not in data:
        for actor in data["characters"].values():
            if (SETS in actor or DORMANT in actor or any(INSTANCE in row
                for key in ("equipment", "inventory") for row in _rows(actor, key))):
                raise ValueError("Отсутствует каталог пользовательских предметов")
        return
    catalog = data[CATALOG]
    abilities._object(catalog, {"version", "templates", "sets"}, "Каталог предметов")
    abilities._integer(catalog["version"], "Версия каталога предметов", VERSION, VERSION)
    for row in abilities._mapping(catalog["templates"], "Шаблоны предметов").values():
        _template(data, row)
    for row in abilities._mapping(catalog["sets"], "Комплекты").values():
        _set(data, row)
    ids = set()
    for actor in data["characters"].values():
        if not actor.get("sheet_profile") and not _hero(actor):
            if SETS in actor or DORMANT in actor:
                raise ValueError("Свойства предметов требуют стандартного листа")
            continue
        if _hero(actor):
            for slot, row in actor["equipment"].items():
                if INSTANCE in row and (not row["equipped"] or hero_slot(actor, row["slot"]) != slot):
                    raise ValueError("Пользовательский предмет Калисты находится не в своей ячейке")
            if any(row.get("equipped") for row in actor.get("equipment_reserve", ()) if INSTANCE in row):
                raise ValueError("Предмет в резерве Калисты помечен надетым")
        for key in ("equipment", "inventory"):
            rows = _rows(actor, key)
            worn = [item.get("slot") for item in rows if item.get("equipped")]
            for item in rows:
                if INSTANCE not in item:
                    continue
                abilities._id(item.get("id"), "ID экземпляра предмета")
                if item["id"] in ids:
                    raise ValueError("Повторяется ID экземпляра предмета")
                ids.add(item["id"])
                meta = item[INSTANCE]
                abilities._object(meta, {"template", "snapshot", "states", "overrides", "charges_left"},
                                  "Экземпляр предмета")
                abilities._reference(meta["template"], catalog["templates"], "Шаблон экземпляра")
                spec = meta["snapshot"]
                _template(data, spec)
                if _hero(actor):
                    _hero_compatible(actor, item)
                if bool(spec["slot"]) != (key == "equipment") or (spec["slot"] and item["slot"] != spec["slot"]):
                    raise ValueError("Экземпляр находится вне своей ячейки")
                if key == "equipment" and item["equipped"] and worn.count(item["slot"]) != 1:
                    raise ValueError("В ячейке уже есть надетый предмет")
                if key == "inventory":
                    abilities._integer(item["qty"], "Количество", 0, 10**12 if spec["stackable"] else 1)
                    if item.get("use") is not None:
                        raise ValueError("Экземпляр использует способность из шаблона")
                abilities._integer(meta["charges_left"], "Заряды экземпляра", 0, spec["charges"])
                if spec["charges"] and bool(item["qty"]) != bool(meta["charges_left"]):
                    raise ValueError("Количество и заряды расходника расходятся")
                abilities._object(meta["overrides"], (), "Индивидуальные поправки", spec["bonuses"])
                for name, value in meta["overrides"].items():
                    abilities._number(value, name)
                _validate_states(data, meta["states"])
                if set(meta["states"]) != set(_use_ids(spec)):
                    raise ValueError("Не совпадают свойства и состояние экземпляра")
        validate_source_states(data, actor)


def validate_source_states(data, actor):
    catalog = _catalog(data)
    for source, states in abilities._mapping(actor.get(SETS, {}), "Состояния комплектов").items():
        _validate_states(data, states)
        set_id, _, threshold = source.rpartition(":")
        if (set_id not in catalog["sets"] or not threshold.isdecimal()
                or not any(str(tier["count"]) == threshold for tier in catalog["sets"][set_id]["tiers"])):
            raise ValueError("Не найден порог сохранённого комплекта")
    balances = actor.get(abilities.OWNER_STATE, {}).get("resources", {})
    _refs(actor.get(DORMANT, []), balances, "Запасы экипировки")
    for row in _active_bundles(data, actor):
        _refs(row["resources"], balances, "Активные ресурсы экипировки")
    for source, tier in _tiers(data, actor):
        if _hero(actor):
            _hero_stats(tier["bonuses"])
        if set(tier["abilities"]) - actor.get(SETS, {}).get(source, {}).keys():
            raise ValueError("Отсутствует состояние активного комплекта")


def _publish(data, candidate):
    from kalista_engine import validate_current_save

    validate_current_save(candidate)
    data.update(candidate)


def put_template(data, identity, record, *, template_id=None, update=False):
    abilities._gm(identity)
    _outside(data)
    ident = template_id or uuid4().hex
    abilities._id(ident, "ID шаблона")
    candidate = deepcopy(data)
    templates = candidate.setdefault(CATALOG, deepcopy(_catalog(data)))["templates"]
    if (ident in templates) != update:
        raise ValueError("Шаблон не найден или ID уже занят")
    templates[ident] = deepcopy(record)
    _publish(data, candidate)
    return ident


def copy_template(data, identity, template_id, *, name, new_id=None):
    abilities._gm(identity)
    records = _catalog(data)["templates"]
    abilities._reference(template_id, records, "Исходный шаблон")
    return put_template(data, identity, {**records[template_id], "name": name}, template_id=new_id)


def put_set(data, identity, record, *, set_id=None, update=False):
    abilities._gm(identity)
    _outside(data)
    ident = set_id or uuid4().hex
    abilities._id(ident, "ID комплекта")
    candidate = deepcopy(data)
    sets = candidate.setdefault(CATALOG, deepcopy(_catalog(data)))["sets"]
    if (ident in sets) != update:
        raise ValueError("Комплект не найден или ID уже занят")
    _set(candidate, record)
    if update and {tier["count"] for tier in sets[ident]["tiers"]} - {tier["count"] for tier in record["tiers"]}:
        raise ValueError("Существующий порог комплекта нельзя удалить")
    sets[ident] = deepcopy(record)
    for token, character_id in character_bindings(candidate).items():
        actor = candidate["characters"][character_id]
        if actor.get("sheet_profile") or _hero(actor):
            _refresh(candidate, actor, token)
    _publish(data, candidate)
    return ident


def create_instance(data, identity, template_id, *, quantity=1):
    abilities._gm(identity)
    _outside(data)
    return _make_instance(data, template_id, quantity)


def _make_instance(data, template_id, quantity):
    records = _catalog(data)["templates"]
    abilities._reference(template_id, records, "Шаблон")
    spec = deepcopy(records[template_id])
    abilities._integer(quantity, "Количество", 1, 10**12 if spec["stackable"] else 1)
    meta = dict(template=template_id, snapshot=spec, states=_state(data, _use_ids(spec)),
                overrides={}, charges_left=spec["charges"])
    item = dict(id=uuid4().hex, name=spec["name"], rarity=spec["rarity"], custom_item=meta)
    if spec["slot"]:
        item.update(slot=spec["slot"], bonuses=deepcopy(spec["bonuses"]),
                    description=spec["description"], equipped=False)
    else:
        item.update(type=spec["category"], qty=quantity, desc=spec["description"], use=None)
    return item


def grant_item(data, identity, character_id, template_id, *, quantity=1, campaign_id=None):
    return grant_instance(data, identity, character_id,
                          create_instance(data, identity, template_id, quantity=quantity), campaign_id=campaign_id)


def grant_items(data, identity, character_ids, quantities):
    """Issue a batch through the same instance factory and publish once."""
    abilities._gm(identity)
    _outside(data)
    if not character_ids or len(character_ids) != len(set(character_ids)):
        raise ValueError("Выберите получателей")
    candidate = deepcopy(data)
    for character_id in character_ids:
        actor = _sheet(candidate, character_id)
        token = next(token for token, key in character_bindings(candidate).items() if key == character_id)
        owner = equipment_owner(candidate, token)
        for template, quantity in quantities.items():
            abilities._integer(quantity, "Количество", 1, 100)
            records = _catalog(candidate)["templates"]
            abilities._reference(template, records, "Шаблон")
            stackable = records[template]["stackable"]
            for _ in range(1 if stackable else quantity):
                item = create_instance(candidate, identity, template, quantity=quantity if stackable else 1)
                _add_instance(actor, item, owner)
    _publish(data, candidate)


def grant_instance(data, identity, character_id, instance, *, campaign_id=None):
    abilities._gm(identity)
    _outside(data)
    if not isinstance(instance, dict) or INSTANCE not in instance or instance.get("equipped"):
        raise ValueError("Требуется созданный экземпляр со снятой экипировкой")
    result = deepcopy(instance)
    candidate = deepcopy(data)
    actor = _sheet(candidate, character_id, campaign_id)
    token = next(token for token, key in character_bindings(candidate).items() if key == character_id)
    _add_instance(actor, result, equipment_owner(candidate, token))
    _publish(data, candidate)
    return result["id"]


def _find(actor, item_id, collection):
    for item in _rows(actor, collection):
        if item.get("id") == item_id and INSTANCE in item:
            return item
    raise ValueError("Экземпляр предмета не найден")


def merge_stacks(data, identity, character_id, first_id, second_id, *, campaign_id=None):
    """Merge untouched identical stacks without resetting source counters."""
    abilities._gm(identity)
    _outside(data)
    if first_id == second_id:
        raise ValueError("Укажите две разные стопки")
    candidate = deepcopy(data)
    actor = _sheet(candidate, character_id, campaign_id)
    first = _find(actor, first_id, "inventory")
    second = _find(actor, second_id, "inventory")
    meta = first[INSTANCE]
    if (not meta["snapshot"]["stackable"] or first["qty"] < 1 or second["qty"] < 1
            or {key: value for key, value in first.items() if key not in {"id", "qty"}}
            != {key: value for key, value in second.items() if key not in {"id", "qty"}}
            or meta["states"] != _state(candidate, _use_ids(meta["snapshot"]))):
        raise ValueError("Складывать можно только одинаковые неиспользованные стопки")
    first["qty"] += second["qty"]
    _rows(actor, "inventory").remove(second)
    _publish(data, candidate)
    return first_id


def equip_item(data, identity, character_id, item_id, *, equipped=True, campaign_id=None):
    _outside(data)
    _controller(data, identity, character_id)
    abilities._boolean(equipped, "Состояние экипировки")
    candidate = deepcopy(data)
    actor = _sheet(candidate, character_id, campaign_id)
    item = _find(actor, item_id, "equipment")
    if equipped and _level(actor) < item[INSTANCE]["snapshot"]["min_level"]:
        raise ValueError("Уровень ниже требования предмета")
    if _hero(actor):
        from kalista_loot import move_root_gear

        move_root_gear(actor, item, hero_slot(actor, item["slot"]), equipped)
    else:
        if equipped:
            for other in actor["sheet_profile"]["equipment"]:
                if other["slot"] == item["slot"]:
                    other["equipped"] = False
        item["equipped"] = equipped
    token = next(token for token, key in character_bindings(candidate).items() if key == character_id)
    _refresh(candidate, actor, token)
    _publish(data, candidate)


def configure_instance(data, identity, character_id, item_id, *, overrides=None, charges_left=None,
                       quantity=None, name=None, campaign_id=None):
    abilities._gm(identity)
    _outside(data)
    candidate = deepcopy(data)
    actor = _sheet(candidate, character_id, campaign_id)
    item = next((row for key in ("equipment", "inventory") for row in _rows(actor, key)
                 if row.get("id") == item_id and INSTANCE in row), None)
    if item is None:
        raise ValueError("Экземпляр предмета не найден")
    meta = item[INSTANCE]
    if overrides is not None:
        meta["overrides"] = deepcopy(overrides)
    if charges_left is not None:
        meta["charges_left"] = charges_left
    if quantity is not None:
        if "qty" not in item:
            raise ValueError("Экипировка хранится отдельными экземплярами")
        abilities._integer(quantity, "Количество")
        item["qty"] = quantity
    if name is not None:
        item["name"] = name
    token = next(token for token, key in character_bindings(candidate).items() if key == character_id)
    _refresh(candidate, actor, token)
    _publish(data, candidate)


def preview_template(data, identity, template_id, level, *, overrides=None):
    abilities._gm(identity)
    xp_needed(level)
    records = _catalog(data)["templates"]
    abilities._reference(template_id, records, "Шаблон")
    spec = records[template_id]
    overrides = overrides or {}
    abilities._object(overrides, (), "Индивидуальные поправки", spec["bonuses"])
    return _scale(spec["bonuses"], spec["scaling"], level, overrides)


def preview_instance(data, identity, character_id, item_id, level, *, campaign_id=None):
    from kalista_growth import effective_item

    abilities._gm(identity)
    xp_needed(level)
    actor = _sheet(data, character_id, campaign_id)
    item = _find(actor, item_id, "equipment")
    return instance_bonuses(item, effective_item(item, level=level)["bonuses"], level)


def list_catalog(data, identity):
    abilities._gm(identity)
    return deepcopy(_catalog(data))


def write_item_operation(path, identity, expected_revision, operation, *args, **kwargs):
    from kalista_engine import migrate_save
    from kalista_storage import StaleState, read_state, write_state

    import kalista_item_loot as loot

    if operation not in (loot.put_table, loot.bind_table, loot.roll_table, loot.resolve, grant_items, put_template, copy_template, put_set, grant_item, grant_instance, merge_stacks, configure_instance, equip_item, use_item):
        raise ValueError("Неизвестная операция с предметом")
    saved, revision = read_state(path)
    if revision != expected_revision:
        raise StaleState("Кампания изменилась")
    if saved is None:
        raise ValueError("Кампания не найдена")
    data = migrate_save(saved)
    result = operation(data, identity, *args, **kwargs)
    if operation is use_item and not result:
        return result, revision
    return result, write_state(path, data, expected_revision, migrate_save)


def consumable_sources(actor):
    for item in _rows(actor, "inventory"):
        if INSTANCE in item:
            for ident, state in item[INSTANCE]["states"].items():
                yield f"consume:{item['id']}", ident, state


def _controller(data, identity, character_id):
    from kalista_auth import Identity

    if not isinstance(identity, Identity) or (identity.role == "gm" and identity.controller_id != "gm"):
        raise ValueError("Требуется авторизованный контроллер")
    require_character(data, identity, character_id)


def _usable_item(data, character_id, item_id, campaign_id):
    actor = _sheet(data, character_id, campaign_id)
    return _usable_item_for(actor, item_id)


def _usable_item_for(actor, item_id):
    item = _find(actor, item_id, "inventory")
    meta = item[INSTANCE]
    spec = meta["snapshot"]
    if (spec["use_ability"] is None or item["qty"] < 1 or _level(actor) < spec["min_level"]
            or (spec["charges"] and not meta["charges_left"])):
        raise ValueError("Предмет недоступен: проверьте количество, уровень и заряды")
    return item


def _check_target(data, target):
    if target is not None:
        from kalista_engine import hp_fields, participant

        actor = participant(data, target)
        if actor is None or actor[hp_fields(actor)[0]] <= 0 or target in data.get("turn_excluded", ()):
            raise ValueError("Выбранная цель расходника недоступна")


def use_problem(data, identity, character_id, item_id, target=None):
    from kalista_ability_runtime import _activation

    try:
        _controller(data, identity, character_id)
        _check_target(data, target)
        item = _usable_item(data, character_id, item_id, None)
        _activation(data, identity, character_id, item[INSTANCE]["snapshot"]["use_ability"], target, item=item)
    except ValueError as exc:
        return str(exc)
    return None


def use_item(data, identity, character_id, item_id, *, target=None, campaign_id=None):
    from kalista_ability_runtime import _activate, atomic

    _controller(data, identity, character_id)

    @atomic
    def apply(candidate):
        _check_target(candidate, target)
        item = _usable_item(candidate, character_id, item_id, campaign_id)
        meta = item[INSTANCE]
        spec = meta["snapshot"]
        ability_id = spec["use_ability"]
        if not _activate(candidate, identity, character_id, ability_id, target, item=item):
            return False
        _spend_item(item)
        return True

    if CATALOG not in data or abilities.COMPONENT not in data:
        raise ValueError("У предмета нет применяемой способности")
    return apply(data)


def _spend_item(item):
    meta = item[INSTANCE]
    if meta["snapshot"]["charges"]:
        meta["charges_left"] -= 1
        if meta["charges_left"] == 0:
            item["qty"] = 0
    else:
        item["qty"] -= 1


def protect_sheet_items(previous, replacement, *, equipment=False, combat=False, level=1):
    """Ordinary sheet forms may toggle custom gear, but cannot forge instance state."""
    def records(rows):
        return {row["id"]: {**row} for row in rows if INSTANCE in row}

    old, new = records(previous), records(replacement)
    if old.keys() != new.keys():
        raise ValueError("Состав пользовательских предметов изменяется через каталог")
    for ident, row in new.items():
        before = old[ident]
        if equipment and row["equipped"] != before["equipped"]:
            if combat or row["equipped"] and level < row[INSTANCE]["snapshot"]["min_level"]:
                raise ValueError("Предмет нельзя надеть или снять в текущем состоянии")
            row["equipped"] = before["equipped"]
        if row != before:
            raise ValueError("Параметры пользовательского предмета изменяет ведущий")
    if equipment:
        worn = [row["slot"] for row in replacement if row["equipped"]]
        if any(row["equipped"] and INSTANCE in row and worn.count(row["slot"]) != 1 for row in replacement):
            raise ValueError("В ячейке уже есть надетый предмет")
