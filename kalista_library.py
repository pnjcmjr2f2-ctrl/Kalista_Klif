"""Portable definitions, dependency graphs and revision-checked publication."""
from copy import deepcopy
import json
from pathlib import Path
from uuid import NAMESPACE_URL, uuid4, uuid5

import kalista_abilities as a
import kalista_engine as e
import kalista_enemy_generation as generation
import kalista_enemy_templates as enemies
import kalista_item_loot as loot
import kalista_items as items
import kalista_scenarios as scenarios
from kalista_characters import COMPANION_ID, HERO_ID, character_bindings, register_character
from kalista_player_model import create_character_sheet
from kalista_storage import StaleState, read_state, restore_backup, revision, write_state

VERSION = 1
KINDS = dict(character="Персонажи", ability="Способности", resource="Ресурсы", item="Предметы",
             set="Комплекты", enemy="Противники", archetype="Архетипы",
             generation="Профили генерации", loot="Таблицы добычи", scenario="Сценарии")
LEGACY = {HERO_ID: "player", COMPANION_ID: "ally"}
LOCATIONS = {
    "ability": (a.COMPONENT, "abilities"), "resource": (a.COMPONENT, "resources"),
    "item": (items.CATALOG, "templates"), "set": (items.CATALOG, "sets"),
    "enemy": (enemies.KEY, "templates"), "archetype": (enemies.KEY, "archetypes"),
    "generation": (enemies.KEY, "generation_profiles"), "loot": (loot.KEY, "tables"),
}
CHAR_FIELDS = {"race", "klass", "portrait_url", "biography", "level", "base_stats", "free_points",
               "mana_max", "formula_adjustments", "resist_adjustments", "actions", "equipment",
               "abilities", "resources", "gear", "stat_adjustments", "notes", "rules_text"}
MAX_BYTES = 8 * 1024 * 1024


def _key(kind, ident):
    return f"{kind}:{ident}"


def _split(key):
    if not isinstance(key, str):
        raise ValueError("Неправильный ключ определения")
    kind, sep, ident = key.partition(":")
    if not sep or kind not in KINDS:
        raise ValueError(f"Неизвестный вид компонента «{key}»")
    a._id(ident, "ID определения")
    return kind, ident


def _meta(record):
    a._object(record, {"name", "description", "tags", "category", "notes"}, "Метаданные библиотеки")
    for key in ("name", "description", "category", "notes"):
        a._text(record[key], key, required=key == "name")
    a._sequence(record["tags"], "Теги")
    for tag in record["tags"]:
        a._text(tag, "Тег", required=True)
    if len(set(record["tags"])) != len(record["tags"]):
        raise ValueError("Повторяющиеся теги")


def metadata(name, description="", tags=(), category="", notes=""):
    result = dict(name=name, description=description, tags=list(tags), category=category, notes=notes)
    _meta(result)
    return result


def _action(row):
    if not isinstance(row, dict):
        raise ValueError("Повреждено действие")
    return {**row, "cooldown_left": 0, "spent": False, "charges_left": row.get("charges_max", 0)}


def _sheet_definition(actor):
    profile = actor.get("sheet_profile")
    if not profile:
        raise ValueError("Шаблон можно сохранить только для стандартного листа")
    record = dict(name=actor["name"], klass=profile["class"], mana_max=actor.get("mana_max", 0))
    for key in ("race", "portrait_url", "biography", "level", "base_stats", "free_points",
                "formula_adjustments", "resist_adjustments", "stat_adjustments"):
        record[key] = deepcopy(profile[key])
    record["rules_text"] = profile.get("abilities", "")
    record["actions"] = [_action(row) for row in actor["actions"]]
    record["equipment"] = [{key: deepcopy(value) for key, value in row.items() if key in
                            {"id", "name", "description", "rarity", "slot", "bonuses", "equipped"}}
                           for row in profile["equipment"] if items.INSTANCE not in row]
    state = actor.get(a.OWNER_STATE, {})
    record["abilities"] = list(state.get("abilities", {}))
    record["resources"] = sorted(set(state.get("resources", {})) - set(actor.get(items.DORMANT, ())))
    record["gear"] = [dict(item=row[items.INSTANCE]["template"], equipped=row["equipped"])
                      for row in profile["equipment"] if items.INSTANCE in row]
    return record


def _scenario_definition(data):
    definition = deepcopy(data["scenario"])
    bindings = character_bindings(data)
    for scene in definition["scenes"].values():
        scene["positions"] = {bindings[token]: point for token, point in scene["positions"].items()}
    reward_links = loot.catalog(data)
    tables = {}
    for field, group in (("enemies", "enemies"), ("scenes", "scenes")):
        tables[field] = {key: reward_links[group][lookup] for key in definition[field]
                         if (lookup := loot.scene_key(definition["id"], key)) in reward_links[group]}
    _reset_scenario_actors(definition)
    return dict(name=definition["name"], definition=definition, tables=tables)


def _reset_scenario_actors(definition):
    for npc in definition["npcs"].values():
        combat = npc.get("combat")
        if combat:
            combat.pop(a.OWNER_STATE, None)
            combat.pop("active_ability_effects", None)
            combat["effects"], combat["dots"] = [], []
            combat["hp"] = combat["hp_max"]
            if "mana_max" in combat:
                combat["mana_current"] = combat["mana_max"]
            combat["actions"] = [_action(row) for row in combat.get("actions", [])]
    for row in definition["enemies"].values():
        if "catalog_template" not in row:
            for field in ("effects", "dots", a.OWNER_STATE, "active_ability_effects", enemies.GEAR, enemies.INSTANCE):
                row.pop(field, None)
            row["hp"] = row["hp_max"]
            if "mana_max" in row:
                row["mana_current"] = row["mana_max"]
            if "actions" in row:
                row["actions"] = [_action(action) for action in row["actions"]]


def _catalogue(data):
    output = {}
    for kind, (key, field) in LOCATIONS.items():
        output.update({_key(kind, ident): row for ident, row in data.get(key, {}).get(field, {}).items()})
    bindings = character_bindings(data)
    for key in [key for key in output if _split(key)[0] == "enemy"]:
        output[key] = deepcopy(output[key])
        for phase in output[key].get("phases", {}).values():
            token = phase.get("participant")
            if token in bindings and token not in LEGACY.values():
                phase["participant"] = "character:" + bindings[token]
    for ident, actor in data["characters"].items():
        if ident not in LEGACY and actor.get("sheet_profile"):
            output[_key("character", ident)] = _sheet_definition(actor)
    if "scenario" in data:
        output[_key("scenario", data["scenario"]["id"])] = _scenario_definition(data)
    return output


def catalogue(data, identity):
    a._gm(identity)
    return deepcopy(_catalogue(data))


def _rewrite(kind, record, resolve):
    """Visit typed references only, leaving text, local IDs and tag expressions intact."""
    def one(holder, field, target):
        if holder.get(field):
            holder[field] = resolve(target, holder[field])

    def many(holder, field, target):
        if field in holder:
            holder[field] = [resolve(target, ident) for ident in holder[field]]

    def keys(holder, field, target):
        if field in holder:
            holder[field] = {resolve(target, ident): value for ident, value in holder[field].items()}

    def condition(node):
        if not node:
            return
        if node.get("field") == "resource":
            one(node, "ref", "resource")
        elif node.get("field") in {"has_ability", "uses"}:
            one(node, "ref", "ability")
        for field in ("all", "any"):
            for entry in node.get(field, []):
                condition(entry)

    def bundle(row):
        many(row, "abilities", "ability")
        many(row, "resources", "resource")

    def participant(holder, field):
        token = holder.get(field)
        if not token or token in LEGACY.values():
            return
        if not token.startswith("character:"):
            raise ValueError(f"Боевая ссылка «{token}» не переносится между кампаниями")
        holder[field] = "character:" + resolve("character", token.removeprefix("character:"))

    if kind == "ability":
        keys(record, "costs", "resource")
        condition(record.get("conditions"))
        for effect in record["effects"]:
            one(effect, "resource", "resource")
            condition(effect.get("conditions"))
            condition(effect.get("duration", {}).get("conditions"))
    elif kind == "item":
        bundle(record)
        one(record, "use_ability", "ability")
    elif kind == "set":
        many(record, "parts", "item")
        for tier in record["tiers"]:
            bundle(tier)
    elif kind == "enemy":
        bundle(record)
        many(record, "equipment", "item")
        one(record, "loot_table", "loot")
        for phase in record.get("phases", {}).values():
            condition(phase.get("conditions"))
            for field in ("enable", "disable"):
                many(phase, field, "ability")
            one(phase, "effect_ability", "ability")
            keys(phase, "resources", "resource")
            participant(phase, "participant")
            one(phase.get("summon", {}), "template", "enemy")
    elif kind == "archetype":
        many(record, "abilities", "ability")
        many(record, "equipment", "item")
    elif kind == "generation":
        one(record, "archetype", "archetype")
    elif kind == "loot":
        for entry in record["entries"]:
            one(entry, "item", "item")
    elif kind == "character":
        bundle(record)
        for entry in record.get("gear", []):
            one(entry, "item", "item")
    elif kind == "scenario":
        definition = record["definition"]
        for npc in definition["npcs"].values():
            one(npc, "character_id", "character")
        for enemy in definition["enemies"].values():
            one(enemy, "catalog_template", "enemy")
        for scene in definition["scenes"].values():
            keys(scene, "positions", "character")
            for entry in scene["opponents"]:
                one(entry, "loot_table", "loot")
        for mapping in record["tables"].values():
            for key, ident in mapping.items():
                mapping[key] = resolve("loot", ident)
    if kind in {"item", "ability", "enemy"}:
        meta = record.get("metadata", {})
        # Unlike recipe IDs, arbitrary metadata strings may be thematic tags.
        if meta.get("archetype"):
            meta["archetype"] = resolve("archetype", meta["archetype"], optional=True)
    return record


def _external(kind, ident):
    return (kind == "character" and ident in LEGACY) or (kind == "archetype" and ident in generation.PROFILES)


def _closure(records, roots):
    found, deps = {}, {}
    queue = list(reversed(roots))
    while queue:
        key = queue.pop()
        if key in found:
            continue
        kind, _ = _split(key)
        if key not in records:
            label, ident = _split(key)
            raise ValueError(f"Отсутствует зависимость «{KINDS[label]} / {ident}»")
        record = deepcopy(records[key])
        found[key] = record
        links = set()

        def visit(target, ident, optional=False):
            ref = _key(target, ident)
            if not _external(target, ident) and (not optional or ref in records):
                links.add(ref)
            return ident

        _rewrite(kind, deepcopy(record), visit)
        equipped = (set(record.get("equipment", [])) if kind == "enemy" else
                    {row["item"] for row in record.get("gear", []) if row["equipped"]} if kind == "character" else set())
        if equipped:
            for other, definition in records.items():
                if other.startswith("set:") and len(equipped.intersection(definition["parts"])) >= definition["tiers"][0]["count"]:
                    links.add(other)
        deps[key] = sorted(links)
        queue.extend(reversed(deps[key]))
    return found, deps


def capture(data, identity, roots, details):
    a._gm(identity)
    return _pack(_catalogue(data), roots, details)


def _pack(records, roots, details):
    _meta(details)
    a._sequence(roots, "Компоненты пакета", nonempty=True)
    if len(roots) != len(set(roots)):
        raise ValueError("Один компонент выбран несколько раз")
    nodes, dependencies = _closure(records, roots)
    return dict(version=VERSION, metadata=deepcopy(details), roots=list(roots), nodes=nodes, dependencies=dependencies)


def combine(identity, packages, details):
    a._gm(identity)
    nodes, roots = {}, []
    for pack in packages:
        validate_package(pack)
        for key, record in pack["nodes"].items():
            if key in nodes and nodes[key] != record:
                raise ValueError(f"В пакетах есть разные версии определения «{key}»")
            nodes[key] = record
        roots.extend(pack["roots"])
    return _pack(nodes, list(dict.fromkeys(roots)), details)


def _structure(package):
    a._object(package, {"version", "metadata", "roots", "nodes", "dependencies"}, "Пакет библиотеки")
    a._integer(package["version"], "Версия пакета", VERSION, VERSION)
    a._sequence(package["roots"], "Состав пакета", nonempty=True)
    if not isinstance(package["nodes"], dict):
        raise ValueError("Компоненты пакета должны быть объектом")
    for key, node in package["nodes"].items():
        kind, ident = _split(key)
        if _external(kind, ident):
            raise ValueError("Встроенное определение нельзя заменить библиотечным пакетом")
        if not isinstance(node, dict):
            raise ValueError(f"Повреждено определение «{key}»")
    try:
        expected = _pack(package["nodes"], package["roots"], package["metadata"])
    except (KeyError, TypeError, AttributeError) as exc:
        raise ValueError("Неверная структура определения или ссылки") from exc
    if expected != package:
        raise ValueError("Состав или граф зависимостей пакета не совпадает с определениями")


def _normalize(key, record, mapping):
    kind, ident = _split(key)
    result = deepcopy(record)
    _rewrite(kind, result, lambda target, ref, optional=False: _split(mapping.get(_key(target, ref), _key(target, ref)))[1])
    if kind == "scenario":
        result["definition"]["id"] = _split(mapping.get(key, key))[1]
    return result


def _plan(data, package, policy):
    if policy not in {"cancel", "copy", "replace"}:
        raise ValueError("Неизвестное правило конфликтов")
    nodes = package["nodes"]
    existing = _catalogue(data)
    mapping = {key: key for key in nodes}
    reserved = set(existing) | set(nodes)
    while True:
        changed = False
        for key, record in nodes.items():
            if mapping[key] != key or key not in existing or _normalize(key, record, mapping) == existing[key]:
                continue
            if policy == "cancel":
                raise ValueError(f"ID «{key}» занят другим определением")
            kind, _ = _split(key)
            if policy == "replace":
                if kind == "character":
                    raise ValueError("Нельзя заменить действующий лист персонажа. Установите независимую копию")
                continue
            index = 1
            while (destination := _key(kind, uuid5(NAMESPACE_URL, f"atlas-library:{key}:{index}").hex)) in reserved:
                index += 1
            mapping[key] = destination
            reserved.add(destination)
            changed = True
        if not changed:
            break
    changes = {}
    for key, record in nodes.items():
        definition = _normalize(key, record, mapping)
        destination = mapping[key]
        if destination not in existing or existing[destination] != definition:
            changes[destination] = definition
    return changes, mapping


def _put(data, kind, ident, record):
    root, collection = LOCATIONS[kind]
    defaults = {a.COMPONENT: dict(version=1, abilities={}, resources={}),
                items.CATALOG: dict(version=1, templates={}, sets={}),
                enemies.KEY: dict(version=1, templates={}), loot.KEY: loot.catalog({})}
    record = deepcopy(record)
    if kind == "enemy":
        for scope in [record, *record.get("phases", {}).values()]:
            if "actions" in scope:
                scope["actions"] = [_action(row) for row in scope["actions"]]
    data.setdefault(root, defaults[root]).setdefault(collection, {})[ident] = record


def _character(data, ident, spec):
    from kalista_player_model import recalc_player

    a._object(spec, {"name"}, "Шаблон персонажа", CHAR_FIELDS)
    config = {key: deepcopy(value) for key, value in spec.items() if key not in
              {"abilities", "resources", "gear", "stat_adjustments", "actions", "equipment", "rules_text"}}
    raw_actions = spec.get("actions", [])
    a._sequence(raw_actions, "Действия персонажа")
    config["actions"] = [_action(row) for row in raw_actions]
    starter = spec.get("equipment", [])
    a._sequence(starter, "Обычная экипировка")
    for gear in starter:
        a._object(gear, {"id", "name", "slot", "bonuses", "equipped"}, "Обычная экипировка",
                  {"description", "rarity"})
    config["equipment"] = starter
    actor = create_character_sheet(**config)
    a._text(spec.get("rules_text", ""), "Описание особенностей листа")
    actor["sheet_profile"]["abilities"] = spec.get("rules_text", "")
    if "stat_adjustments" in spec:
        from kalista_player_model import STATS

        a._object(spec["stat_adjustments"], (), "Поправки к характеристикам", STATS)
        for value in spec["stat_adjustments"].values():
            a._number(value, "Поправка характеристики")
        actor["sheet_profile"]["stat_adjustments"].update(spec["stat_adjustments"])
    token = f"character:{ident}"
    register_character(data, ident, actor, combat_token=token, controller_role="gm")
    actor = data["characters"][ident]
    component = items._abilities(data)
    items._refs(spec.get("abilities", []), component["abilities"], "Способности персонажа")
    items._refs(spec.get("resources", []), component["resources"], "Ресурсы персонажа")
    if spec.get("abilities") or spec.get("resources"):
        actor[a.OWNER_STATE] = {"abilities": items._state(data, spec.get("abilities", [])),
                                "resources": {key: {"current": component["resources"][key]["initial"]}
                                              for key in spec.get("resources", [])}}
    gear_rows = spec.get("gear", [])
    a._sequence(gear_rows, "Предметы персонажа")
    for row in gear_rows:
        a._object(row, {"item", "equipped"}, "Предмет персонажа")
        a._boolean(row["equipped"], "Надет")
        instance = items._make_instance(data, row["item"], 1)
        if "slot" not in instance:
            raise ValueError("Для шаблона листа требуется экипируемый предмет")
        instance["equipped"] = row["equipped"]
        items._add_instance(actor, instance, token)
    from kalista_characters import equipment_owner

    recalc_player(actor, owner=equipment_owner(data, token), data=data)
    actor["hp"] = actor["hp_max"]


def _install_scenario(data, identity, ident, record):
    a._object(record, {"name", "definition", "tables"}, "Сценарий библиотеки")
    definition = deepcopy(record["definition"])
    _reset_scenario_actors(definition)
    if definition["id"] != ident:
        raise ValueError("ID сценария не совпадает с ключом")
    a._object(record["tables"], {"enemies", "scenes"}, "Награды сценария")
    tokens = {key: token for token, key in character_bindings(data).items()}
    for scene in definition["scenes"].values():
        try:
            scene["positions"] = {tokens[key]: position for key, position in scene["positions"].items()}
        except KeyError as exc:
            raise ValueError("Нет персонажа для расстановки сценария") from exc
    if "scenario" in data:
        if data["scenario"]["id"] != ident:
            raise ValueError("Целевая кампания уже содержит другой сценарий")
        scenarios.revise_scenario(data, identity, definition)
    else:
        scenarios.install_scenario(data, identity, definition)
    for field in ("enemies", "scenes"):
        links = record["tables"][field]
        a._object(links, (), "Награды сценария", definition[field])
        binding = loot.catalog(data)[field]
        for key in definition[field]:
            lookup = loot.scene_key(ident, key)
            if key in links:
                loot._edit(data)[field][lookup] = links[key]
            else:
                binding.pop(lookup, None)


def _apply(data, identity, package, policy):
    items._outside(data)
    changes, mapping = _plan(data, package, policy)
    candidate = deepcopy(data)
    tokens = {ident: token for token, ident in character_bindings(candidate).items()}
    for key, record in changes.items():
        kind, ident = _split(key)
        if kind == "enemy":
            for phase in record.get("phases", {}).values():
                token = phase.get("participant", "")
                if token.startswith("character:"):
                    phase["participant"] = tokens.get(token.removeprefix("character:"), token)
        if kind in LOCATIONS:
            _put(candidate, kind, ident, record)
    for key, record in changes.items():
        kind, ident = _split(key)
        if kind == "character":
            _character(candidate, ident, record)
    scenarios_to_install = [(ident, record) for key, record in changes.items()
                            for kind, ident in [_split(key)] if kind == "scenario"]
    if len(scenarios_to_install) > 1:
        raise ValueError("За одну операцию можно установить один сценарий в кампанию")
    for ident, record in scenarios_to_install:
        _install_scenario(candidate, identity, ident, record)
    e.validate_current_save(candidate)
    return candidate, mapping


def validate_package(package):
    _structure(package)
    from kalista_auth import Identity

    gm = Identity("gm", "gm")
    records = package["nodes"]
    common = {key: value for key, value in records.items() if _split(key)[0] != "scenario"}
    scenarios_only = {key: value for key, value in records.items() if _split(key)[0] == "scenario"}
    variants = [{**common, key: value} for key, value in scenarios_only.items()] or [common]
    try:
        for nodes in variants:
            for key, record in nodes.items():
                kind, ident = _split(key)
                if kind == "scenario" and record["definition"]["id"] != ident:
                    raise ValueError("ID сценария не совпадает с ключом")
            _apply(e.migrate_save(e.DEFAULT), gm, {"nodes": nodes}, "cancel")
    except (KeyError, TypeError, AttributeError) as exc:
        raise ValueError("Повреждено определение в пакете") from exc


def preview_install(data, identity, package, policy="cancel"):
    a._gm(identity)
    _structure(package)
    _, mapping = _apply(data, identity, package, policy)
    return mapping


def preview_changes(data, identity, package, policy="cancel"):
    a._gm(identity)
    mapping = preview_install(data, identity, package, policy)
    existing = _catalogue(data)
    return {key: ("copy" if key != target else
                  "new" if key not in existing else
                  "reuse" if _normalize(key, package["nodes"][key], mapping) == existing[key] else "replace")
            for key, target in mapping.items()}


def install(path, identity, expected_revision, package, policy="cancel"):
    a._gm(identity)
    _structure(package)
    state, current = read_state(path)
    if current != expected_revision:
        raise StaleState("Кампания изменилась. Обновите предпросмотр")
    data = e.migrate_save(e.DEFAULT if state is None else state)
    candidate, mapping = _apply(data, identity, package, policy)
    return mapping, write_state(path, candidate, current, e.migrate_save)


def export_json(identity, package):
    a._gm(identity)
    validate_package(package)
    return json.dumps(package, ensure_ascii=False, indent=2, allow_nan=False)


def import_json(identity, payload):
    a._gm(identity)
    if len(payload) > MAX_BYTES:
        raise ValueError("Файл пакета превышает 8 МиБ")

    def object_pairs(pairs):
        result = dict(pairs)
        if len(result) != len(pairs):
            raise ValueError("В JSON есть повторяющийся ключ")
        return result

    def invalid_number(token):
        raise ValueError(f"Недопустимое число «{token}»")

    try:
        package = json.loads(payload, object_pairs_hook=object_pairs, parse_constant=invalid_number)
        validate_package(package)
    except (UnicodeError, RecursionError) as exc:
        raise ValueError("Не удалось прочитать пакет") from exc
    return package


def _state(state):
    a._object(state, {"version", "entries"}, "Хранилище библиотеки")
    a._integer(state["version"], "Версия библиотеки", VERSION, VERSION)
    for package in a._mapping(state["entries"], "Библиотека").values():
        _structure(package)
    return state


def read(path, identity):
    a._gm(identity)
    path = Path(path)
    if path.parent.is_symlink() or any(item.is_symlink() for item in (
            path, path.with_suffix(".json.lock"), path.with_suffix(".json.bak"))):
        raise ValueError("Символическая ссылка в пути библиотеки")
    if path.parent.exists():
        state, current = read_state(path)
    else:
        state, current = None, revision("")
    return _state(state if state is not None else dict(version=VERSION, entries={})), current


def update(path, identity, expected_revision, entries, *, replace=False):
    a._gm(identity)
    state, current = read(path, identity)
    if current != expected_revision:
        raise StaleState("Библиотека изменилась. Обновите страницу")
    ids = []
    for ident, pack in entries.items():
        ident = ident or uuid4().hex
        a._id(ident, "Библиотечная запись")
        if ident in state["entries"] and not replace:
            raise ValueError("Уже есть запись с таким ID")
        validate_package(pack)
        state["entries"][ident] = deepcopy(pack)
        ids.append(ident)
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    output = json.dumps(state, ensure_ascii=False, allow_nan=False).encode("utf-8")
    if len(output) > MAX_BYTES:
        raise ValueError("Библиотека превышает 8 МиБ")
    return ids, write_state(path, state, current, _state)


def restore(path, identity, expected_revision):
    a._gm(identity)
    read(path, identity)

    def validate_backup(state):
        _state(state)
        for pack in state["entries"].values():
            validate_package(pack)
        return state

    return restore_backup(path, expected_revision, validate_backup)


def revise_entries(identity, packages, *, add_tags=(), remove_tags=(), category=None, level=None):
    a._gm(identity)
    result = deepcopy(packages)
    if level is not None:
        a._integer(level, "Уровень шаблона", 1, a.MAX_LEVEL)
    for pack in result.values():
        meta = pack["metadata"]
        meta["tags"] = sorted((set(meta["tags"]) | set(add_tags)) - set(remove_tags))
        if category is not None:
            meta["category"] = category
        if level is not None:
            for key in pack["roots"]:
                if _split(key)[0] not in {"enemy", "character", "generation"}:
                    raise ValueError(f"Для «{key}» нет совместимого параметра уровня")
                pack["nodes"][key]["level"] = level
        validate_package(pack)
    return result


def scaled_preview(identity, package, key, levels, overrides=None):
    a._gm(identity)
    _structure(package)
    if key not in package["nodes"]:
        raise ValueError("Компонент не найден в пакете")
    kind, ident = _split(key)
    for level in levels:
        a._integer(level, "Уровень предпросмотра", 1, a.MAX_LEVEL)
    overrides = overrides or {}
    record = package["nodes"][key]
    fields = {}
    if kind == "ability":
        fields = {effect["id"]: (effect["value"], effect.get("scaling")) for effect in record["effects"]
                  if "value" in effect and not effect.get("weapon")}
    elif kind == "resource":
        fields = {"Максимум": (record["maximum"], record.get("maximum_scaling"))}
    elif kind == "item":
        fields = {name: (base, record["scaling"].get(name)) for name, base in record["bonuses"].items()}
    elif kind == "set":
        fields = {f"{tier['count']} · {name}": (base, tier["scaling"].get(name))
                  for tier in record["tiers"] for name, base in tier["bonuses"].items()}
    elif kind == "enemy":
        fields = {name: (base, record.get("scaling", {}).get(name)) for name, base in record.get("stats", {}).items()}
    if overrides.keys() - fields.keys():
        raise ValueError("Неизвестное поле для переопределения")
    for value in overrides.values():
        a._number(value, "Ручное переопределение")
    rows = []
    for name, (base, rule) in fields.items():
        row = {"Параметр": name, "База": base, "Масштабирование": deepcopy(rule), "Переопределение": overrides.get(name)}
        for level in levels:
            value = a.preview_value(base, level, rule, override=overrides.get(name))
            if kind == "resource":
                value = a.resource_maximum(record, {"maximum": overrides[name]} if name in overrides else {}, level)
            elif kind == "item":
                value = items._scale({name: base}, {name: rule}, level, overrides)[name]
            elif kind == "set":
                field = name.split(" · ", 1)[1]
                value = items._scale({field: base}, {field: rule}, level,
                                     {field: overrides[name]} if name in overrides else {})[field]
            row[str(level)] = value
        rows.append(row)
    if kind in {"character", "enemy"}:
        data = e.migrate_save(e.DEFAULT)
        for ref, value in package["nodes"].items():
            target, target_id = _split(ref)
            if target in LOCATIONS:
                _put(data, target, target_id, value)
        if kind == "enemy":
            effective = {}
            for level in levels:
                spec = deepcopy(record)
                for field, value in overrides.items():
                    spec["stats"][field] = a.preview_value(fields[field][0], level, fields[field][1], override=value)
                    spec.get("scaling", {}).pop(field, None)
                _put(data, kind, ident, spec)
                effective[level] = enemies.preview(data, identity, ident, level)
            rows.extend({"Параметр": f"Итог · {field}", **{str(level): actor[field] for level, actor in effective.items()}}
                        for field in ("hp_max", "armor", "attack_damage", "initiative"))
        else:
            for level in levels:
                state = deepcopy(data)
                _character(state, ident, {**record, "level": level})
                actor = state["characters"][ident]
                for field in ("hp_max", "armor", "attack_damage", "initiative", "spell_power"):
                    row = next((item for item in rows if item["Параметр"] == field), None)
                    if row is None:
                        row = {"Параметр": field}
                        rows.append(row)
                    row[str(level)] = actor[field]
    return rows
