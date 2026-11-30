"""Campaign templates for advanced enemies, using the standard combat participants."""
from copy import deepcopy
from random import Random
from uuid import uuid4

import kalista_abilities as a
import kalista_engine as e
import kalista_items as items
from kalista_map import ensure_positions, point

KEY = "enemy_templates"
INSTANCE = "enemy_template_state"
GEAR = "enemy_catalog_gear"
DIFFICULTIES = {"Обычный", "Элитный", "Босс"}
SIZES = {"Мелкий", "Обычный", "Крупный", "Огромный"}
STATS = {"hp_max", "armor", "attack_damage", "initiative", "spell_power", "critical_chance", "mana_max"}
BONUSES = {"Броня": "armor", "Атака": "attack_damage", "Сила заклинаний": "spell_power",
           "Шанс крита": "critical_chance"}
TRIGGERS = {"manual", "combat_start", "round_start", "round_end", "turn_start", "turn_end",
            "hp_changed", "resource_spent", "resource_restored", "death", "action_resolved"}
MAX_SUMMONS = 24


def validate_metadata(row):
    a._object(row, (), "Метаданные подбора",
              {"archetype", "min_level", "max_level", "difficulties", "tags", "power_cost", "requires", "excludes"})
    for field in ("archetype",):
        if field in row:
            a._text(row[field], "Архетип")
    low = row.get("min_level", 1)
    a._integer(low, "Начальный уровень подбора", 1, a.MAX_LEVEL)
    a._integer(row.get("max_level", a.MAX_LEVEL), "Конечный уровень подбора", low, a.MAX_LEVEL)
    for field in ("tags", "requires", "excludes", "difficulties"):
        values = row.get(field, [])
        a._sequence(values, field)
        for value in values:
            if field == "difficulties":
                a._choice(value, DIFFICULTIES, "Категория сложности")
            else:
                a._text(value, field, required=True)
        if len(values) != len(set(values)):
            raise ValueError("Повтор в метаданных подбора")
    a._number(row.get("power_cost", 0), "Стоимость силы", 0)


def fits_budget(records, *, max_count, max_power):
    """Check a candidate selection without choosing or modifying catalogue entries."""
    a._integer(max_count, "Максимум свойств")
    a._number(max_power, "Бюджет силы", 0)
    return (len(records) <= max_count
            and sum(record.get("metadata", {}).get("power_cost", 0) for record in records) <= max_power)


def list_templates(data, identity):
    a._gm(identity)
    return deepcopy(definitions(data))


def definitions(data):
    return data.get(KEY, {}).get("templates", {})


def _stats(values, scaling):
    a._object(values, (), "Характеристики врага", STATS)
    a._object(scaling, (), "Масштабирование врага", values)
    for key, value in values.items():
        a._number(value, key, 0, 95 if key == "critical_chance" else 10**12)
        if key == "hp_max" and value < 1:
            raise ValueError("Максимум HP должен быть положительным")
    for rule in scaling.values():
        a._scaling(rule)


def _resists(values):
    a._object(values, (), "Сопротивления", e.ELEMENTS)
    for key, value in values.items():
        a._number(value, key, -100, 95)


def _summon_spec(row, templates):
    a._object(row, {"template"}, "Подкрепление", {"count", "level", "limit", "positions", "initiative", "reward"})
    a._reference(row["template"], templates, "Шаблон подкрепления")
    count = row.get("count", 1)
    a._integer(count, "Размер подкрепления", 1, MAX_SUMMONS)
    a._integer(row.get("limit", MAX_SUMMONS), "Лимит подкрепления", count, MAX_SUMMONS)
    if "level" in row:
        a._integer(row["level"], "Уровень подкрепления", 1, a.MAX_LEVEL)
    if "initiative" in row:
        a._integer(row["initiative"], "Инициатива подкрепления")
    a._boolean(row.get("reward", False), "Награда за подкрепление")
    if "positions" in row:
        a._sequence(row["positions"], "Позиции подкрепления")
        if len(row["positions"]) != count:
            raise ValueError("Требуется позиция для каждого противника")
        for position in row["positions"]:
            point(position)


def _phases(data, spec, templates):
    component = items._abilities(data)
    phases = a._mapping(spec.get("phases", {}), "Фазы")
    for phase, row in phases.items():
        a._object(row, {"trigger"}, "Фаза", {"conditions", "from", "limit", "after_turns",
                  "participant", "stats", "resists", "actions", "enable", "disable", "effect_ability",
                  "heal", "resources", "remove_status", "summon", "tactics"})
        a._choice(row["trigger"], TRIGGERS, "Событие фазы")
        if row.get("conditions") is not None:
            a._conditions(row["conditions"], component["abilities"], component["resources"])
        a._integer(row.get("limit", 1), "Лимит фазы", 1, 8)
        if row.get("limit", 1) > 1 and (not row.get("from") or not row.get("conditions")):
            raise ValueError("Повторяемой фазе нужны исходная фаза и условие")
        if "from" in row:
            a._reference(row["from"], phases, "Исходная фаза")
        if "participant" in row:
            a._id(row["participant"], "Токен участника фазы")
            if row["trigger"] != "death":
                raise ValueError("Токен участника доступен для события гибели")
        if "after_turns" in row:
            a._integer(row["after_turns"], "Количество личных ходов", 1)
        _stats(row.get("stats", {}), {})
        _resists(row.get("resists", {}))
        if "actions" in row:
            e.validate_character_actions(deepcopy(row["actions"]))
        allowed = {key: None for key in spec.get("abilities", [])}
        for field in ("enable", "disable"):
            items._refs(row.get(field, []), allowed, "Способности фазы")
        if "effect_ability" in row:
            a._reference(row["effect_ability"], allowed, "Способность перехода")
            if component["abilities"][row["effect_ability"]]["trigger"] != "manual":
                raise ValueError("Для перехода фазы нужна активная способность")
        a._integer(row.get("heal", 0), "Лечение при переходе")
        a._object(row.get("resources", {}), (), "Запасы фазы", spec.get("resources", []))
        for value in row.get("resources", {}).values():
            a._integer(value, "Изменение ресурса фазы", -10**12)
        if "remove_status" in row:
            a._choice(row["remove_status"], e.EFFECT_KINDS, "Снимаемый эффект")
        if "tactics" in row:
            a._text(row["tactics"], "Тактика фазы")
        if "summon" in row:
            _summon_spec(row["summon"], templates)


def _definition(data, spec, templates):
    from kalista_item_loot import catalog

    a._object(spec, {"name", "level"}, "Шаблон противника", {"description", "difficulty", "size", "strength",
              "stats", "resists", "actions", "attack_type", "abilities", "resources", "equipment", "phases",
              "loot_table", "xp", "currency", "scaling", "metadata"})
    a._text(spec["name"], "Имя противника", required=True)
    a._text(spec.get("description", ""), "Описание противника")
    a._integer(spec["level"], "Уровень противника", 1, a.MAX_LEVEL)
    a._choice(spec.get("difficulty", "Обычный"), DIFFICULTIES, "Сложность")
    a._choice(spec.get("size", "Обычный"), SIZES, "Размер")
    a._number(spec.get("strength", 1), "Сила противника", .5, 3)
    _stats(spec.get("stats", {}), spec.get("scaling", {}))
    _resists(spec.get("resists", {}))
    a._choice(spec.get("attack_type", "Физический"), e.DAMAGE_TYPES, "Тип атаки")
    e.validate_character_actions(deepcopy(spec.get("actions", [])))
    component = items._abilities(data)
    for key in ("abilities", "resources"):
        items._refs(spec.get(key, []), component[key], key)
    catalog_items = items._catalog(data)["templates"]
    items._refs(spec.get("equipment", []), catalog_items, "Снаряжение врага")
    slots = set()
    for key in spec.get("equipment", []):
        row = catalog_items[key]
        if row["slot"]:
            if row["slot"] in slots:
                raise ValueError("Повторяется ячейка экипировки противника")
            slots.add(row["slot"])
            _gear_stats(row["bonuses"])
    _phases(data, spec, templates)
    if "loot_table" in spec:
        a._reference(spec["loot_table"], catalog(data)["tables"], "Таблица добычи")
    if "xp" in spec:
        a._integer(spec["xp"], "Базовый опыт награды")
    _currency(spec.get("currency", {}))
    if "metadata" in spec:
        validate_metadata(spec["metadata"])


def _currency(row):
    a._object(row, (), "Валюта награды", {"gold", "silver", "copper"})
    for value in row.values():
        a._integer(value, "Количество монет")


def _gear_stats(bonuses):
    unsupported = bonuses.keys() - BONUSES.keys() - set(e.ELEMENTS)
    if unsupported:
        raise ValueError("Противник не поддерживает бонусы " + ", ".join(sorted(unsupported)))


def _apply_stats(data, enemy):
    from kalista_growth import effective_item

    state = enemy[INSTANCE]
    values = state["stats"]
    for key, value in values.items():
        enemy[key] = value
    enemy["resists"] = deepcopy(state["resists"])
    gear = enemy[GEAR]["equipment"]
    bonuses = [items.instance_bonuses(item, effective_item(item, level=enemy["level"])["bonuses"], enemy["level"])
               for item in gear if item["equipped"]]
    bonuses.extend(items.set_bonuses(data, enemy))
    for row in bonuses:
        _gear_stats(row)
        for key, value in row.items():
            if key in BONUSES:
                field = BONUSES[key]
                enemy[field] = enemy.get(field, 0) + (value/100 if field == "spell_power" else value)
            else:
                enemy["resists"][key] = enemy["resists"].get(key, 0) + value
    for key in ("armor", "attack_damage"):
        enemy[key] = max(0, round(enemy[key]))
    enemy["spell_power"] = max(0, enemy.get("spell_power", 0))
    enemy["critical_chance"] = min(95, max(0, enemy.get("critical_chance", 0)))
    enemy["hp"] = min(enemy["hp"], enemy["hp_max"])
    if "mana_max" in values:
        enemy["mana_current"] = min(enemy.get("mana_current", 0), values["mana_max"])
    else:
        enemy.pop("mana_max", None)
        enemy.pop("mana_current", None)


def _build(data, ident, level, *, rng=None):
    spec = definitions(data)[ident]
    tier = spec.get("difficulty", "Обычный")
    level = spec["level"] if level is None else level
    enemy = e.gen_enemy(level, spec.get("size", "Обычный"), tier == "Элитный",
                        tier == "Босс", spec.get("strength", 1), rng=rng)
    enemy.update(level=level, name=spec["name"], description=spec.get("description", ""), is_boss=tier == "Босс",
                 is_elite=tier == "Элитный", side="Враг", effects=[], actions=deepcopy(spec.get("actions", [])),
                 attack_type=spec.get("attack_type", "Физический"))
    stats = {key: enemy.get(key, 0) for key in STATS if key != "mana_max"}
    for key, base in spec.get("stats", {}).items():
        value = a.preview_value(base, level, spec.get("scaling", {}).get(key))
        stats[key] = min(95, max(0, value)) if key == "critical_chance" else max(
            int(key == "hp_max"), value if key == "spell_power" else round(value))
    enemy["hp"] = stats["hp_max"]
    if "mana_max" in stats:
        enemy["mana_current"] = stats["mana_max"]
    enemy[INSTANCE] = dict(template=ident, stats=stats, resists=enemy["resists"] | spec.get("resists", {}),
                           phases=deepcopy(spec.get("phases", {})), current=None, uses={}, turns=0, action_charges={},
                           summons=0, summoned=False, rewarded=True, reward={
                               key: deepcopy(spec[key]) for key in ("xp", "currency", "loot_table") if key in spec})
    enemy[a.OWNER_STATE] = {"abilities": items._state(data, spec.get("abilities", [])),
                            "resources": {key: {"current": items._abilities(data)["resources"][key]["initial"]}
                                          for key in spec.get("resources", [])}}
    enemy[GEAR] = {"equipment": [], "inventory": []}
    from kalista_growth import ensure_growth

    for template in spec.get("equipment", []):
        item = items._make_instance(data, template, 1)
        if "slot" in item:
            item["equipped"] = level >= item[items.INSTANCE]["snapshot"]["min_level"]
            ensure_growth(item, "enemy:"+ident, level)
            enemy[GEAR]["equipment"].append(item)
        else:
            enemy[GEAR]["inventory"].append(item)
    state = enemy[INSTANCE]
    state.update(initial_stats=deepcopy(state["stats"]), initial_resists=deepcopy(state["resists"]),
                 initial_actions=deepcopy(enemy["actions"]))
    items._sync(data, enemy)
    _apply_stats(data, enemy)
    return enemy


def preview(data, identity, ident, level=None, *, seed=0):
    a._gm(identity)
    a._reference(ident, definitions(data), "Шаблон противника")
    return _build(data, ident, level, rng=Random(seed))


def put_template(data, identity, spec, *, template_id=None, update=False):
    a._gm(identity)
    items._outside(data)
    candidate = deepcopy(data)
    ident = template_id or uuid4().hex
    a._id(ident, "ID шаблона")
    templates = candidate.setdefault(KEY, {"version": 1, "templates": {}})["templates"]
    if (ident in templates) != update:
        raise ValueError("Шаблон отсутствует или ID занят")
    templates[ident] = deepcopy(spec)
    items._publish(data, candidate)
    return ident


def copy_template(data, identity, ident, name, *, new_id=None):
    a._gm(identity)
    a._reference(ident, definitions(data), "Шаблон противника")
    return put_template(data, identity, {**definitions(data)[ident], "name": name}, template_id=new_id)


def _spawn(data, template, *, level=None, position=None, initiative=None, summoned=False, rewarded=True):
    a._reference(template, definitions(data), "Шаблон противника")
    enemy = _build(data, template, level, rng=Random())
    ident = data["next_enemy_id"]
    while any(row["id"] == ident for key in ("enemies", "defeated_enemies") for row in data.get(key, ())):
        ident += 1
    enemy.update(id=ident)
    enemy[INSTANCE].update(summoned=summoned, rewarded=rewarded)
    if initiative is not None:
        enemy["initiative"] = enemy[INSTANCE]["stats"]["initiative"] = initiative
    data["next_enemy_id"] = ident + 1
    data["enemies"].append(enemy)
    token = f"enemy:{ident}"
    ensure_positions(data)
    if position is not None:
        location = point(position)
        if any(value == location and key != token for key, value in data["positions"].items()):
            raise ValueError("Позиция подкрепления занята")
        data["positions"][token] = location
    e.validate_action_state(data)
    enemy[INSTANCE]["initial_actions"] = deepcopy(enemy["actions"])
    if data["combat_active"]:
        e.register_enemy(data, enemy)
        e.refresh_turn_order(data)
    return token


def add_enemy(data, identity, template, *, level=None, position=None):
    a._gm(identity)
    a._reference(template, definitions(data), "Шаблон противника")
    candidate = deepcopy(data)
    token = _spawn(candidate, template, level=level, position=position)
    items._publish(data, candidate)
    return token


def put_archetype(data, identity, ident, record):
    from kalista_enemy_generation import PROFILES, validate_profile

    a._gm(identity)
    items._outside(data)
    a._id(ident, "ID архетипа")
    if ident in PROFILES:
        raise ValueError("Встроенный профиль архетипа доступен для копирования")
    validate_profile(record)
    candidate = deepcopy(data)
    catalogue = candidate.setdefault(KEY, {"version": 1, "templates": {}})
    catalogue.setdefault("archetypes", {})[ident] = deepcopy(record)
    items._publish(data, candidate)


def add_group(data, identity, drafts):
    """Publish new templates and their independent instances in one operation."""
    a._gm(identity)
    a._sequence(drafts, "Группа противников", nonempty=True)
    if len(drafts) > 24:
        raise ValueError("В группе допускается до 24 противников")
    candidate = deepcopy(data)
    catalogue = candidate.setdefault(KEY, {"version": 1, "templates": {}})
    tokens = []
    for draft in drafts:
        ident = uuid4().hex
        _definition(candidate, draft, catalogue["templates"])
        catalogue["templates"][ident] = deepcopy(draft)
        tokens.append(_spawn(candidate, ident))
    items._publish(data, candidate)
    return tokens


def _reinforce(data, token, spec):
    owner = e.participant(data, token)
    state = owner[INSTANCE]
    if state["summoned"] or owner["hp"] <= 0:
        return []
    count = spec.get("count", 1)
    battle = data["battle_rewards"]
    if (state["summons"] + count > spec.get("limit", MAX_SUMMONS)
            or battle.get("summons", 0) + count > MAX_SUMMONS):
        return []
    state["summons"] += count
    battle["summons"] = battle.get("summons", 0) + count
    tokens = []
    positions = spec.get("positions", [None]*count)
    for position in positions:
        new = _spawn(data, spec["template"], level=spec.get("level", owner["level"]),
                    position=position, initiative=spec.get("initiative"), summoned=True,
                    rewarded=spec.get("reward", False))
        if "scenario_scene_id" in owner:
            unit = e.participant(data, new)
            unit["scenario_scene_id"] = owner["scenario_scene_id"]
            encounter = data["scenario_progress"]["encounter"]
            if encounter is not None:
                encounter["enemy_ids"].append(unit["id"])
        tokens.append(new)
    return tokens


def _replace_actions(data, enemy, actions):
    charges = enemy[INSTANCE]["action_charges"]
    for action in enemy["actions"]:
        if action.get("charges_max"):
            charges[action["id"]] = action["charges_left"]
    enemy["actions"] = deepcopy(actions)
    for action in enemy["actions"]:
        if action["id"] in charges:
            action["charges_left"] = min(action.get("charges_left", action.get("charges_max", 0)), charges[action["id"]])
    e.validate_action_state(data)


def prepare_combat(data):
    for enemy in data["enemies"]:
        if INSTANCE not in enemy:
            continue
        state = enemy[INSTANCE]
        state.update(current=None, uses={}, summons=0, turns=0, stats=deepcopy(state["initial_stats"]),
                     resists=deepcopy(state["initial_resists"]))
        _replace_actions(data, enemy, state["initial_actions"])
        enemy.pop("tactics", None)
        for entry in enemy[a.OWNER_STATE]["abilities"].values():
            entry["enabled"] = True
        _apply_stats(data, enemy)


def _transition(data, token, ident, row, event):
    from kalista_ability_runtime import _condition, _resource, _run, heal

    enemy = e.participant(data, token)
    state = enemy[INSTANCE]
    source = row.get("from")
    if (enemy["hp"] <= 0 or state["uses"].get(ident, 0) >= row.get("limit", 1)
            or (source is not None and state["current"] != source)
            or state["turns"] < row.get("after_turns", 0)
            or ("participant" in row and event.get("target") != row["participant"])
            or not _condition(data, row.get("conditions"), token, event)):
        return False
    state["current"] = ident
    state["uses"][ident] = state["uses"].get(ident, 0) + 1
    for key, value in row.get("stats", {}).items():
        state["stats"][key] = value if key in {"spell_power", "critical_chance"} else round(value)
    state["resists"].update(row.get("resists", {}))
    if "actions" in row:
        _replace_actions(data, enemy, row["actions"])
    for field, enabled in (("enable", True), ("disable", False)):
        for key in row.get(field, []):
            enemy[a.OWNER_STATE]["abilities"][key]["enabled"] = enabled
    if "tactics" in row:
        enemy["tactics"] = row["tactics"]
    if "remove_status" in row:
        enemy["effects"][:] = [effect for effect in enemy["effects"] if effect["kind"] != row["remove_status"]]
    _apply_stats(data, enemy)
    if row.get("heal"):
        heal(data, token, token, row["heal"], origin="phase")
    for key, delta in row.get("resources", {}).items():
        _resource(data, token, key, delta, clamp=True, origin="phase")
    if "effect_ability" in row:
        key = row["effect_ability"]
        definition = data[a.COMPONENT]["abilities"][key]
        _run(data, token, key, definition, dict(event, source=token, origin="phase"),
             enemy[a.OWNER_STATE]["abilities"][key])
    if "summon" in row:
        _reinforce(data, token, row["summon"])
    e.refresh_turn_order(data)
    return True


def phase_event(data, event):
    if not data["combat_active"]:
        return
    trigger = event["trigger"]
    if trigger not in TRIGGERS - {"manual"}:
        return
    for enemy in list(data["enemies"]):
        if INSTANCE not in enemy:
            continue
        token = f"enemy:{enemy['id']}"
        state = enemy[INSTANCE]
        if trigger in {"turn_start", "turn_end", "action_resolved"} and event.get("source") != token:
            continue
        if trigger == "hp_changed" and event.get("target") != token:
            continue
        if trigger in {"resource_spent", "resource_restored"} and event.get("source") != token:
            continue
        if trigger == "turn_end":
            state["turns"] += 1
        for key, row in state["phases"].items():
            if row["trigger"] == trigger and _transition(data, token, key, row, event):
                break


def _gm_enemy(data, identity, token):
    a._gm(identity)
    if not isinstance(token, str) or not token.startswith("enemy:"):
        raise ValueError("Нужен токен противника")
    enemy = e.participant(data, token)
    if INSTANCE not in enemy:
        raise ValueError("У противника отсутствует расширенный шаблон")
    return enemy


def switch_phase(data, identity, token, phase):
    from kalista_ability_runtime import atomic

    @atomic
    def apply(candidate):
        enemy = _gm_enemy(candidate, identity, token)
        row = enemy[INSTANCE]["phases"].get(phase)
        if (not candidate["combat_active"] or not row or row["trigger"] != "manual"
                or not _transition(candidate, token, phase, row, dict(trigger="manual", source=token, target=token))):
            raise ValueError("Ручной переход к этой фазе недоступен")

    return apply(data)


def summon(data, identity, token, spec):
    from kalista_ability_runtime import atomic

    @atomic
    def apply(candidate):
        _gm_enemy(candidate, identity, token)
        if not candidate["combat_active"]:
            raise ValueError("Подкрепления доступны во время боя")
        _summon_spec(spec, definitions(candidate))
        tokens = _reinforce(candidate, token, spec)
        if not tokens:
            raise ValueError("Исчерпан лимит подкреплений или призыватель сам был призван")
        return tokens

    return apply(data)


def activate(data, identity, token, ability, *, target=None, item_id=None):
    from kalista_ability_runtime import _activate, atomic

    @atomic
    def apply(candidate):
        enemy = _gm_enemy(candidate, identity, token)
        item = None
        if item_id is not None:
            item = items._usable_item_for(enemy, item_id)
            ability_id = item[items.INSTANCE]["snapshot"]["use_ability"]
            items._check_target(candidate, target)
        else:
            ability_id = ability
        result = _activate(candidate, identity, None, ability_id, target, item=item, enemy_token=token)
        if result and item is not None:
            items._spend_item(item)
        return result

    return apply(data)


def write_operation(path, identity, expected_revision, operation, *args, **kwargs):
    from kalista_storage import StaleState, read_state, write_state

    a._gm(identity)
    from kalista_enemy_drops import configure, put_settings
    from kalista_enemy_generation import put_preset

    if operation not in (put_template, copy_template, add_enemy, activate, switch_phase, summon, configure, put_settings, put_archetype, add_group, put_preset):
        raise ValueError("Неизвестная операция с противником")
    saved, rev = read_state(path)
    if rev != expected_revision:
        raise StaleState("Кампания изменилась")
    if saved is None:
        raise ValueError("Кампания не найдена")
    candidate = e.migrate_save(saved)
    result = operation(candidate, identity, *args, **kwargs)
    return result, rev if result is False else write_state(path, candidate, rev, e.migrate_save)


def validate(data):
    from kalista_item_loot import catalog

    templates = definitions(data)
    if KEY in data:
        a._object(data[KEY], {"version", "templates"}, "Каталог противников", {"archetypes", "generation_profiles"})
        from kalista_enemy_generation import validate_preset, validate_profile

        for row in a._mapping(data[KEY].get("archetypes", {}), "Архетипы").values():
            validate_profile(row)
        for row in a._mapping(data[KEY].get("generation_profiles", {}), "Профили генерации").values():
            validate_preset(data, row)
        a._integer(data[KEY]["version"], "Версия каталога противников", 1, 1)
        for spec in a._mapping(templates, "Каталог противников").values():
            _definition(data, spec, templates)
    ids = {row["id"] for actor in data["characters"].values() for group in ("equipment", "inventory")
           for row in items._rows(actor, group) if items.INSTANCE in row}
    for enemy in data["enemies"] + data.get("defeated_enemies", []):
        if INSTANCE not in enemy:
            if GEAR in enemy or a.OWNER_STATE in enemy:
                raise ValueError("Расширенные данные без шаблона противника")
            continue
        state = enemy[INSTANCE]
        a._object(state, {"template", "stats", "resists", "phases", "current", "uses", "turns",
                 "summons", "summoned", "rewarded", "reward", "initial_stats", "initial_resists",
                 "initial_actions", "action_charges"}, "Боевой экземпляр противника")
        a._reference(state["template"], templates, "Шаблон экземпляра")
        a._integer(enemy["level"], "Уровень противника", 1, a.MAX_LEVEL)
        for field in ("stats", "initial_stats"):
            _stats(state[field], {})
        for field in ("resists", "initial_resists"):
            _resists(state[field])
        e.validate_character_actions(deepcopy(state["initial_actions"]))
        owner = enemy.get(a.OWNER_STATE)
        component = items._abilities(data)
        a._validate_owner(owner, component["abilities"], component["resources"], enemy["level"], enemy)
        _phases(data, {**state, "abilities": list(owner["abilities"]), "resources": list(owner["resources"])}, templates)
        if state["current"] is not None:
            a._reference(state["current"], state["phases"], "Текущая фаза")
        for key, count in a._mapping(state["uses"], "Счётчики фаз").items():
            a._reference(key, state["phases"], "Фаза счётчика")
            a._integer(count, "Число переходов", 1, state["phases"][key].get("limit", 1))
        for field in ("summoned", "rewarded"):
            a._boolean(state[field], field)
        for amount in a._mapping(state["action_charges"], "Заряды действий").values():
            a._integer(amount, "Заряды действия")
        a._integer(state["turns"], "Ходы противника")
        a._integer(state["summons"], "Вызванные подкрепления", 0, MAX_SUMMONS)
        reward = state["reward"]
        a._object(reward, (), "Награда экземпляра", {"xp", "currency", "loot_table"})
        if "loot_table" in reward:
            a._reference(reward["loot_table"], catalog(data)["tables"], "Таблица добычи")
        if "xp" in reward:
            a._integer(reward["xp"], "Базовый опыт награды")
        _currency(reward.get("currency", {}))
        a._object(enemy.get(GEAR), {"equipment", "inventory"}, "Инвентарь противника")
        for group, rows in enemy[GEAR].items():
            a._sequence(rows, "Предметы противника")
            for item in rows:
                a._id(item.get("id"), "ID предмета противника")
                if item["id"] in ids:
                    raise ValueError("Повторяется ID предмета противника")
                ids.add(item["id"])
                if "drop_rule" in item:
                    from kalista_enemy_drops import validate_rule

                    validate_rule(item["drop_rule"])
                meta = item[items.INSTANCE]
                a._reference(meta["template"], items._catalog(data)["templates"], "Шаблон предмета")
                spec = meta["snapshot"]
                items._template(data, spec)
                items._validate_states(data, meta["states"])
                if set(meta["states"]) != set(items._use_ids(spec)) or bool(spec["slot"]) != (group == "equipment"):
                    raise ValueError("Повреждено состояние предмета противника")
                a._integer(meta["charges_left"], "Заряды предмета", 0, spec["charges"])
                if group == "inventory":
                    a._integer(item["qty"], "Количество предметов")
                else:
                    _gear_stats(spec["bonuses"])
        items.validate_source_states(data, enemy)
    for row in data.get("scenario", {}).get("enemies", {}).values():
        if "catalog_template" in row:
            a._reference(row["catalog_template"], templates, "Шаблон противника сценария")
    for scene in data.get("scenario", {}).get("scenes", {}).values():
        for placement in scene["opponents"]:
            if "loot_table" in placement:
                a._reference(placement["loot_table"], catalog(data)["tables"], "Таблица добычи столкновения")
