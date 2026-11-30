"""Streamlit forms and read-only sheets for campaign abilities and resources."""
from collections import Counter
from copy import deepcopy
from uuid import uuid4

import streamlit as st

import kalista_abilities as a
import kalista_ability_runtime as runtime
from kalista_auth import require_character
from kalista_characters import character_bindings
from kalista_engine import DAMAGE_TYPES, EFFECT_KINDS, ELEMENTS, participant, participants
from kalista_storage import StaleState

EDIT_PREFIX = "abilityedit:"
TRIGGERS = dict(zip(
    ("manual", "combat_start", "combat_end", "turn_start", "turn_end", "round_end", "attack_attempt",
     "hit", "miss", "critical_hit", "dodge", "damage_dealt", "damage_received", "spell_cast",
     "resource_spent", "resource_restored", "hp_changed", "death", "rest", "action_resolved"),
    ("Вручную", "Начало боя", "Конец боя", "Начало хода", "Конец хода", "Конец раунда",
     "Попытка атаки", "Попадание", "Промах", "Критическое попадание", "Уклонение",
     "Нанесение урона", "Получение урона", "Применение заклинания", "Расход ресурса",
     "Восстановление ресурса", "Изменение HP", "Гибель", "Отдых", "Разрешение атакующего заклинания"),
    strict=True,
))
TYPES = {"active": "Активная", "passive": "Пассивная", "reactive": "Реактивная"}
TARGETS = {"owner": "Владелец", "source": "Источник события", "target": "Цель события",
           "selected": "Выбранная цель", "allies": "Союзники", "enemies": "Противники"}
ACTORS = {key: TARGETS[key] for key in ("owner", "source", "target")}
SCOPES = dict(zip(a.SCOPES, ("Ход", "Раунд", "Бой", "До отдыха", "За всё время"), strict=True))
OPERATIONS = {
    "damage": "Урон", "heal": "Лечение", "shield": "Щит", "resource_change": "Изменение ресурса",
    "status": "Наложить статус", "remove_status": "Снять статус", "stat_modifier": "Поправка к характеристике", "resource_max": "Временная поправка максимума ресурса",
    "outgoing_multiplier": "Множитель исходящего урона", "incoming_multiplier": "Множитель входящего урона",
    "resistance_modifier": "Поправка к сопротивлению", "ignore_defense": "Игнорировать часть защиты",
    "counterattack": "Ответная атака",
}
FIELDS = {
    "hp": "Текущие HP", "hp_max": "Максимальные HP", "hp_percent": "Остаток HP, %", "level": "Уровень",
    "resource": "Запас ресурса", "uses": "Количество применений", "has_status": "Наличие статуса",
    "has_ability": "Наличие способности", "attack_type": "Тип атаки", "damage_type": "Тип урона",
    "element": "Стихия", "distance": "Дистанция, м", "origin": "Происхождение события",
}
EVENT_VALUES = {
    "attack_type": {"melee": "Ближняя", "ranged": "Дальняя", "spell": "Заклинание"},
    "damage_type": dict(zip(DAMAGE_TYPES, DAMAGE_TYPES)), "element": dict(zip(ELEMENTS, ELEMENTS)),
    "origin": {"manual": "Вручную", "attack": "Атака", "spell": "Заклинание", "item": "Предмет",
               "status": "Статус", "ability": "Способность", "counterattack": "Контратака", "system": "Система", "phase": "Фаза"},
}
COMPARISONS = {"eq": "=", "ne": "≠", "lt": "<", "le": "≤", "gt": ">", "ge": "≥"}
GROUPS = {"all": "Все условия (И)", "any": "Любое условие (ИЛИ)"}
DURATIONS = {"": "По правилам способности", "personal_turns": "Личные ходы", "rounds": "Раунды",
             "until_event": "До события", "once": "Одно срабатывание", "permanent": "Бессрочно"}
SCALING = {"": "Без масштабирования", "fixed": "Фиксированное", "linear": "Линейное",
           "percent": "Процент от базы", "step": "Ступени", "threshold": "Пороги"}
RESETS = {"empty": "До нуля", "initial": "До начального запаса", "maximum": "До максимума"}


def _button(label, *, key, **kwargs):
    return st.button(label, key="click:"+key, **kwargs)


EDITOR_VALUES = "_ability_editor_values"


def _values():
    return st.session_state.setdefault(EDITOR_VALUES, {})


def _remember(key):
    _values()[key] = st.session_state[key]


def _track(key):
    return {"on_change": _remember, "args": (key,)} if key.startswith(EDIT_PREFIX) else {}


def _saved(key, default):
    return _values().get(key, default) if key.startswith(EDIT_PREFIX) else default


def _clear(prefix):
    for store in (st.session_state, _values()):
        for key in list(store):
            if str(key).startswith(prefix):
                del store[key]


def _input(widget, label, *args, value, key, **kwargs):
    return widget(label, *args, value=_saved(key, value), key=key, **_track(key), **kwargs)


def _labels(names):
    counts = Counter(names.values())
    seen = Counter()
    labels = {}
    for key, name in names.items():
        seen[name] += 1
        labels[key] = f"{name} ({seen[name]})" if counts[name] > 1 else name
    return labels


def _names(records):
    return _labels({key: row["name"] for key, row in records.items()})


def _pick(label, choices, key, value=None):
    if not choices:
        raise ValueError(f"{label}: сначала добавьте запись в каталог")
    values = list(choices)
    value = _saved(key, value)
    return st.selectbox(label, values, index=values.index(value) if value in choices else 0,
                        format_func=choices.__getitem__, key=key, **_track(key))


def _many(label, choices, key, values=()):
    selected = _saved(key, values)
    return st.multiselect(label, list(choices), default=[value for value in selected if value in choices],
                          format_func=choices.__getitem__, key=key, **_track(key))


def _count(label, key, value, minimum=0, maximum=1000):
    return _input(st.number_input, label, min_value=minimum, max_value=max(maximum, value), value=value, key=key)


def _generation_metadata(prefix, old):
    with st.expander("Подбор противников"):
        if not _input(st.checkbox, "Задать метаданные подбора", value=bool(old), key=prefix+"enabled"):
            return None
        result = {}
        result["archetype"] = _input(st.text_input, "Ограничение по архетипу",
                                    value=old.get("archetype", ""), key=prefix+"archetype")
        result["min_level"] = _count("Уровень подбора от", prefix+"min", old.get("min_level", 1), 1, a.MAX_LEVEL)
        result["max_level"] = _count("Уровень подбора до", prefix+"max", old.get("max_level", a.MAX_LEVEL), 1, a.MAX_LEVEL)
        result["difficulties"] = _many("Категории подбора", {key: key for key in ("Обычный", "Элитный", "Босс")},
                                      prefix+"difficulty", old.get("difficulties", []))
        if _input(st.checkbox, "Включить в случайный подбор", value="power_cost" in old, key=prefix+"random"):
            result["power_cost"] = _input(st.number_input, "Стоимость силы", min_value=0.,
                                          value=float(old.get("power_cost", 0)), key=prefix+"cost")
        for field, label in (("tags", "Тематические теги"), ("requires", "Необходимые теги или ID"),
                             ("excludes", "Несовместимые теги или ID")):
            text = _input(st.text_input, label, value=", ".join(old.get(field, [])), key=prefix+field)
            result[field] = [value.strip() for value in text.split(",") if value.strip()]
        return result


def _scaling(key, old=None):
    old = old or {}
    mode = _pick("Масштабирование", SCALING, key+"mode", old.get("mode", ""))
    if not mode:
        return None
    key += mode+":"
    result = {"mode": mode}
    if mode in {"linear", "percent", "step"}:
        label = "Процент за уровень" if mode == "percent" else "Прибавка за шаг"
        result["rate"] = _input(st.number_input, label, value=float(old.get("rate", 0)), key=key+"rate")
    if mode == "step":
        result["levels"] = _count("Уровней на шаг", key+"levels", old.get("levels", 1), 1, a.MAX_LEVEL)
    if mode == "threshold":
        rows = old.get("thresholds", [])
        count = _count("Количество порогов", key+"count", len(rows) or 1, 1)
        result["thresholds"] = []
        for index in range(count):
            row = rows[index] if index < len(rows) else {"level": min(a.MAX_LEVEL, index+1), "value": 0}
            left, right = st.columns(2)
            level = _input(left.number_input, "Начальный уровень", 1, a.MAX_LEVEL, value=row["level"], key=f"{key}{index}:level")
            value = _input(right.number_input, "Значение на пороге", value=float(row["value"]), key=f"{key}{index}:value")
            result["thresholds"].append({"level": level, "value": value})
    for field, label in (("min", "Нижний предел"), ("max", "Верхний предел")):
        if _input(st.checkbox, label, value=field in old, key=key+field+"enabled"):
            result[field] = _input(st.number_input, label+" · значение", value=float(old.get(field, 0)), key=key+field)
    return result


def _conditions(key, old, abilities, resources, *, depth=0, optional=True):
    old = old or {}
    modes = {"leaf": "Одно сравнение"}
    if depth < 15:
        modes.update(GROUPS)
    if optional:
        modes = {"": "Без условий", **modes}
    default = next((group for group in GROUPS if group in old), "leaf" if old or not optional else "")
    mode = _pick("Условие", modes, key+"mode", default)
    if not mode:
        return None
    key += mode+":"
    if mode in GROUPS:
        children = old.get(mode, [])
        count = _count("Сравнений в группе", key+"count", len(children) or 2, 1)
        result = []
        for index in range(count):
            st.caption(f"Условие {index+1}")
            result.append(_conditions(f"{key}{index}:", children[index] if index < len(children) else {},
                                      abilities, resources, depth=depth+1, optional=False))
        return {mode: result}
    fields = {field: label for field, label in FIELDS.items()
              if (field != "resource" or resources)
              and (field not in {"uses", "has_ability"} or abilities)}
    field = _pick("Что сравнить", fields, key+"field", old.get("field"))
    old = old if old.get("field") == field else {}
    key += field+":"
    record = {"field": field}
    flags = {"has_status", "has_ability"}
    if field not in EVENT_VALUES and field != "distance":
        record["actor"] = _pick("Участник", ACTORS, key+"actor", old.get("actor"))
    references = {"uses": abilities, "has_ability": abilities, "has_status": EFFECT_KINDS, "resource": resources}
    if field in references:
        record["ref"] = _pick("Проверяемая запись", references[field], key+"ref", old.get("ref"))
    if field == "uses":
        record["scope"] = _pick("Период применений", SCOPES, key+"scope", old.get("scope"))
    ops = COMPARISONS if field not in flags | EVENT_VALUES.keys() else {k: COMPARISONS[k] for k in ("eq", "ne")}
    record["op"] = _pick("Сравнение", ops, key+"op", old.get("op"))
    if field in EVENT_VALUES:
        value = _pick("Значение сравнения", EVENT_VALUES[field], key+"value", old.get("value"))
    elif field in flags:
        value = _pick("Значение сравнения", {True: "Есть", False: "Нет"}, key+"value", old.get("value"))
    elif field in {"distance", "hp_percent"}:
        value = _input(st.number_input, "Значение сравнения", min_value=0.0, value=float(old.get("value", 0)), key=key+"value")
    else:
        value = _count("Значение сравнения", key+"value", old.get("value", int(field == "level")),
                       minimum=int(field == "level"), maximum=10**12)
    record["value"] = value
    return record


def _effect(key, old, abilities, resources, *, manual):
    kinds = {kind: label for kind, label in OPERATIONS.items() if kind not in {"resource_change", "resource_max"} or resources}
    kind = _pick("Вид эффекта", kinds, key+"kind", old.get("kind"))
    previous = old if old.get("kind") == kind else {}
    stable = key+"id"
    if stable not in st.session_state:
        st.session_state[stable] = old["id"] if old else uuid4().hex
    effect = {"id": st.session_state[stable], "kind": kind}
    key += kind+":"
    targets = TARGETS if manual else {k: v for k,v in TARGETS.items() if k != "selected"}
    target = _pick("Цель эффекта", {"": "Общая цель способности", **targets}, key+"target", previous.get("target", ""))
    if target:
        effect["target"] = target
    fields = a.OPERATIONS[kind]
    if "damage_type" in fields:
        effect["damage_type"] = _pick("Тип урона", EVENT_VALUES["damage_type"], key+"damage", previous.get("damage_type"))
    if "status" in fields:
        effect["status"] = _pick("Статус", EFFECT_KINDS, key+"status", previous.get("status"))
    if "element" in fields or (kind == "status" and effect["status"] in {"dot", "resist"}):
        options = EVENT_VALUES["damage_type" if effect.get("status") == "dot" else "element"]
        effect["element"] = _pick("Стихия эффекта", options, key+"element", previous.get("element", "Огонь"))
    if "resource" in fields:
        effect["resource"] = _pick("Ресурс эффекта", resources, key+"resource", previous.get("resource"))
    if "stat" in fields:
        choices = dict(a.SUPPORTED_STATS)
        old_stat = previous.get("stat", "armor")
        if old_stat not in choices:
            choices[old_stat] = "Прежняя неподдерживаемая поправка"
            st.warning("Выберите поддерживаемую характеристику, чтобы использовать эффект в бою.")
        effect["stat"] = _pick("Характеристика", choices, key+"stat", old_stat)
    if kind == "ignore_defense":
        element = _pick("Область пробития", {"": "Все типы урона", **EVENT_VALUES["element"]},
                        key+"penetration-element", previous.get("element", ""))
        if element:
            effect["element"] = element
        with st.expander("Фильтр применения пробития"):
            conditions = _conditions(key+"filter:", previous.get("conditions"), abilities, resources)
            if conditions is not None:
                effect["conditions"] = conditions
    if kind == "damage" and _input(st.checkbox, "Считать заклинанием",
                                    value=previous.get("attack_type") == "spell", key=key+"spell"):
        effect["attack_type"] = "spell"
    if kind == "resource_change" and _input(st.checkbox, "Остановиться у границы запаса",
            value=previous.get("clamp", False), key=key+"clamp"):
        effect["clamp"] = True
    weapon = kind == "counterattack" and _input(st.checkbox, "Использовать атаку оружием и проверку попадания",
                                            value=previous.get("weapon", False), key=key+"weapon")
    if weapon:
        effect.update(weapon=True, damage_type="Физический", value=0)
    elif "value" in fields:
        effect["value"] = _input(st.number_input, "Величина эффекта", value=float(previous.get("value", 1)), key=key+"value")
    if kind in a.TEMPORARY:
        old_duration = previous.get("duration", {})
        unit = _pick("Длительность", DURATIONS, key+"duration", old_duration.get("unit", ""))
        if unit:
            clock = {"unit": unit}
            if unit in {"personal_turns", "rounds"}:
                clock["count"] = _count("Периодов действия", key+unit, old_duration.get("count", 1), 1)
            if unit == "until_event":
                clock["event"] = _pick("Событие окончания", TRIGGERS, key+"event", old_duration.get("event"))
                clock["actor"] = _pick("Участник события окончания", ACTORS, key+"actor", old_duration.get("actor"))
                for flag, label in (("keep_after_combat", "Сохранять после боя"), ("end_on_rest", "Снять при отдыхе")):
                    if _input(st.checkbox, label, value=old_duration.get(flag, False), key=key+flag):
                        clock[flag] = True
                with st.expander("Фильтр окончания"):
                    condition = _conditions(key+"expiry:", old_duration.get("conditions"), abilities, resources)
                    if condition is not None:
                        clock["conditions"] = condition
            effect["duration"] = clock
        stack = previous.get("stacking", {})
        mode = _pick("Повторное применение", {"refresh": "Обновить длительность", "stack": "Накапливать"},
                     key+"stack", stack.get("mode"))
        if mode == "stack":
            effect["stacking"] = {"mode": "stack", "limit": _count("Максимум стаков", key+"limit",
                                  stack.get("limit", 2), 1, 100)}
        elif stack.get("mode") == "refresh":
            effect["stacking"] = stack
    if "value" in fields and not weapon:
        with st.expander("Рост эффекта по уровням"):
            scale = _scaling(key+"scaling:", previous.get("scaling"))
        if scale:
            effect["scaling"] = scale
    return effect


def _condition_text(node, abilities, resources):
    if node is None:
        return "Без условий"
    for group, joiner in (("all", " и "), ("any", " или ")):
        if group in node:
            return "(" + joiner.join(_condition_text(row, abilities, resources) for row in node[group]) + ")"
    field = node["field"]
    refs = {"resource": resources, "has_ability": abilities, "uses": abilities, "has_status": EFFECT_KINDS}
    ref = f" · {refs[field].get(node['ref'], 'Запись недоступна')}" if field in refs else ""
    actor = f"{ACTORS[node['actor']]} · " if "actor" in node else ""
    scope = f" · {SCOPES[node['scope']]}" if "scope" in node else ""
    value = EVENT_VALUES.get(field, {}).get(node["value"], node["value"])
    if isinstance(value, bool):
        value = "есть" if value else "нет"
    return f"{actor}{FIELDS[field]}{ref}{scope} {COMPARISONS[node['op']]} {value}"


def _summary(record, ability_names, resource_names, *, level=None, overrides=None):
    st.write(f"{TYPES[record['activation']]} · {TRIGGERS[record['trigger']]} · {record['chance']*100:g}%")
    st.caption(_condition_text(record["conditions"], ability_names, resource_names))
    if record["costs"]:
        st.write("Стоимость · " + ", ".join(f"{resource_names[key]}: {cost}" for key, cost in record["costs"].items()))
    if record["limits"]:
        st.caption("Лимиты · " + ", ".join(f"{SCOPES[k]}: {value}" for k, value in record["limits"].items()))
    for effect in record["effects"]:
        text = OPERATIONS[effect["kind"]]
        if effect["kind"] == "stat_modifier":
            text = a.SUPPORTED_STATS.get(effect["stat"], "Неподдерживаемая поправка")
        if effect.get("weapon"):
            text += " · от атаки оружием"
        details = [effect[k] for k in ("damage_type", "element") if k in effect]
        if "status" in effect:
            details.append(EFFECT_KINDS[effect["status"]])
        if "resource" in effect:
            details.append(resource_names[effect["resource"]])
        if details:
            text += " · " + ", ".join(details)
        targets = [effect["target"]] if "target" in effect else record["targets"]
        text += " · " + ", ".join(TARGETS[t] for t in targets)
        if "value" in effect and not effect.get("weapon"):
            value = effect["value"] if level is None else a.preview_value(
                effect["value"], level, effect.get("scaling"), override=(overrides or {}).get(effect["id"]))
            text += f" · {value:g}"
        if "duration" in effect:
            duration = effect["duration"]
            text += " · " + DURATIONS[duration["unit"]]
            if "count" in duration:
                text += f" ({duration['count']})"
            if duration["unit"] == "until_event":
                text += " · " + TRIGGERS[duration["event"]] + " · " + ACTORS[duration["actor"]]
                if "conditions" in duration:
                    text += " · " + _condition_text(duration["conditions"], ability_names, resource_names)
        if effect.get("stacking", {}).get("mode") == "stack":
            text += f" · стаков до {effect['stacking']['limit']}"
        st.write(text)


def _commit(write, prefix, revision, operation, *args, result=None, **kwargs):
    try:
        result_value = write(revision, operation, *args, **kwargs)
    except StaleState:
        st.error("Кампания изменилась. Черновик сохранён. Обновите игру и перезагрузите нужную форму.")
        return
    except (ValueError, OSError) as exc:
        st.error(str(exc))
        return
    _clear(prefix)
    if result is not None:
        st.session_state[result] = result_value
    st.rerun()


def _form_revision(prefix, revision):
    key = prefix+"revision"
    seen = st.session_state.setdefault(key, revision)
    if seen != revision and not any(key.startswith(prefix) for key in _values()):
        st.session_state[key] = seen = revision
    if seen != revision:
        st.warning("Редактор открыт на прежней ревизии. Перезагрузите форму перед записью.")
        if _button("Перезагрузить форму", key=prefix+"reload"):
            _clear(prefix)
            st.rerun()
    return seen


def _definition_editor(data, identity, catalog, root, revision, write):
    definitions, resources = catalog["abilities"], catalog["resources"]
    ability_names, resource_names = _names(definitions), _names(resources)
    selection = root+"ability-choice"
    redirect = st.session_state.pop(root+"show-ability", None)
    if redirect is not None:
        st.session_state.pop(selection, None)
        _values()[selection] = redirect
    ident = _pick("Определение", {"": "Новая способность", **ability_names}, selection, "")
    old = definitions.get(ident, {})
    prefix = f"{root}definition:{ident or 'new'}:"
    seen = _form_revision(prefix, revision)
    stable_id = ident or st.session_state.setdefault(prefix+"id", uuid4().hex)
    labels = ability_names if ident else {**ability_names, stable_id: "Эта способность"}
    name = _input(st.text_input, "Название способности", value=old.get("name", ""), max_chars=5000, key=prefix+"name")
    description = _input(st.text_area, "Описание способности", value=old.get("description", ""), max_chars=5000, key=prefix+"description")
    activation = _pick("Тип способности", TYPES, prefix+"activation", old.get("activation"))
    manual = activation == "active"
    trigger = "manual" if manual else _pick("Когда срабатывает", {k:v for k,v in TRIGGERS.items() if k != "manual"},
                                              prefix+activation+":trigger", old.get("trigger"))
    targets = _many("Цели способности", TARGETS if manual else {k:v for k,v in TARGETS.items() if k != "selected"},
                    prefix+activation+":targets", old.get("targets", ["owner"]))
    enabled = _input(st.checkbox, "Способность включена", value=old.get("enabled", True), key=prefix+"enabled")
    old_effects = old.get("effects", [])
    count = _count("Количество эффектов", prefix+"count", len(old_effects) or 1, 1, 50)
    effects = []
    for index in range(count):
        st.markdown(f"**Эффект {index+1}**")
        effects.append(_effect(f"{prefix}effect:{index}:", old_effects[index] if index < len(old_effects) else {},
                               labels, resource_names, manual=manual))
    with st.expander("Условия, стоимость и ограничения"):
        conditions = _conditions(prefix+"condition:", old.get("conditions"), labels, resource_names)
        chance = _input(st.slider, "Вероятность, %", 0.0, 100.0, value=float(old.get("chance", 1))*100, key=prefix+"chance")
        cooldown = _count("Перезарядка в личных ходах", prefix+"cooldown", old.get("cooldown", 0))
        charges = _count("Заряды (0 — без ограничения)", prefix+"charges", old.get("charges", 0))
        cost_ids = _many("Какие ресурсы расходуются", resource_names, prefix+"costs", old.get("costs", {}))
        costs = {key: _count("Стоимость · "+resource_names[key], prefix+"cost:"+key,
                             old.get("costs", {}).get(key, 1), 1, 10**12) for key in cost_ids}
        limit_ids = _many("Какие лимиты применять", SCOPES, prefix+"limits", old.get("limits", {}))
        limits = {key: _count("Лимит · "+SCOPES[key], prefix+"limit:"+key,
                              old.get("limits", {}).get(key, 1), 1, 10**12) for key in limit_ids}
        role = None if manual else _pick("Роль владельца в событии", {
            "": "По правилам события", "any": "По правилам события (явно)", "source": "Источник", "target": "Цель",
        }, prefix+"role", old.get("trigger_actor", ""))

    record = dict(name=name, description=description, activation=activation, trigger=trigger, targets=targets,
                  conditions=conditions, enabled=enabled, effects=effects, chance=chance/100, costs=costs,
                  cooldown=cooldown, charges=charges, limits=limits)
    metadata = _generation_metadata(prefix+"generation:", old.get("metadata", {}))
    if metadata:
        record["metadata"] = metadata
    if role:
        record["trigger_actor"] = role
    if manual and not _input(st.checkbox, "Расходовать действие хода", value=old.get("counts_action", True), key=prefix+"consume-action"):
        record["counts_action"] = False
    if activation == "reactive" and trigger == "attack_attempt":
        if _input(st.checkbox, "Реагировать после результата попытки", key=prefix+"after-attempt",
                  value=old.get("reaction_timing") == "after_attack"):
            record["reaction_timing"] = "after_attack"
    with st.expander("Предпросмотр механики"):
        level = _count("Уровень предпросмотра", prefix+"level", 1, 1, a.MAX_LEVEL)
        try:
            _summary(record, labels, resource_names, level=level)
        except ValueError as exc:
            st.warning(str(exc))
    if _button("Проверить способность", key=prefix+"check"):
        try:
            a.put_ability(deepcopy(data), identity, record, ability_id=stable_id, update=bool(ident))
            st.success("Определение прошло проверку")
        except ValueError as exc:
            st.error(str(exc))
    if _button("Сохранить способность", key=prefix+"save", disabled=seen != revision):
        _commit(write, prefix, seen, a.put_ability, record, ability_id=stable_id,
                update=bool(ident), result=root+"show-ability")
    if ident:
        copy_name = _input(st.text_input, "Название копии", value=f"{old['name']} · копия", max_chars=5000, key=prefix+"copy-name")
        if _button("Скопировать способность", key=prefix+"copy", disabled=seen != revision):
            _commit(write, prefix, seen, a.copy_ability, ident, name=copy_name, result=root+"show-ability")


def _resource_editor(data, identity, catalog, root, revision, write):
    records = catalog["resources"]
    select = root+"resource-choice"
    redirect = st.session_state.pop(root+"show-resource", None)
    if redirect is not None:
        st.session_state.pop(select, None)
        _values()[select] = redirect
    ident = _pick("Ресурс каталога", {"": "Новый ресурс", **_names(records)}, select, "")
    old = records.get(ident, {})
    prefix = f"{root}resource:{ident or 'new'}:"
    seen = _form_revision(prefix, revision)
    name = _input(st.text_input, "Название ресурса", value=old.get("name", ""), max_chars=5000, key=prefix+"name")
    description = _input(st.text_area, "Описание ресурса", value=old.get("description", ""), max_chars=5000, key=prefix+"description")
    maximum = _count("Максимальный запас", prefix+"maximum", old.get("maximum", 0), maximum=10**12)
    initial = _count("Начальный запас", prefix+"initial", old.get("initial", 0), maximum=10**12)
    events = {key: label for key, label in TRIGGERS.items() if key not in {"resource_spent", "resource_restored"}}
    with st.expander("Восстановление и сброс"):
        restores = _many("События восстановления", events, prefix+"restore", old.get("restore", {}))
        restore = {key: _count("Восстановить · "+events[key], prefix+"restore:"+key,
                               old.get("restore", {}).get(key, 1), 1, 10**12) for key in restores}
        resets = _many("События сброса", events, prefix+"reset", old.get("reset", {}))
        reset = {key: _pick("Сбросить · "+events[key], RESETS, prefix+"reset:"+key,
                            old.get("reset", {}).get(key)) for key in resets}
    with st.expander("Рост максимального запаса"):
        scaling = _scaling(prefix+"scale:", old.get("maximum_scaling"))
        level = _count("Уровень предпросмотра", prefix+"level", 1, 1, a.MAX_LEVEL)
        try:
            result = round(a.preview_value(maximum, level, scaling))
        except ValueError as exc:
            st.warning(str(exc))
        else:
            st.metric("Максимум на выбранном уровне", result)
    record = dict(name=name, description=description, maximum=maximum, initial=initial, restore=restore, reset=reset)
    if scaling:
        record["maximum_scaling"] = scaling
    if _button("Проверить ресурс", key=prefix+"check"):
        try:
            a.put_resource(deepcopy(data), identity, record, resource_id=ident or None, update=bool(ident))
            st.success("Определение прошло проверку")
        except ValueError as exc:
            st.error(str(exc))
    if _button("Сохранить ресурс", key=prefix+"save", disabled=seen != revision):
        _commit(write, prefix, seen, a.put_resource, record, resource_id=ident or None, update=bool(ident),
                result=root+"show-resource")


def _assignments(data, catalog, campaign_id, root, revision, write, game_write):
    definitions, resources = catalog["abilities"], catalog["resources"]
    names, resource_names = _names(definitions), _names(resources)
    actors = {ident: participant(data, token) for token, ident in character_bindings(data).items()}
    if not actors:
        st.info("Сначала создайте персонажа.")
        return
    labels = _labels({key: actor["name"] for key, actor in actors.items()})
    locked = data["combat_active"]
    if definitions and not locked:
        prefix = root+"batch:"
        seen = _form_revision(prefix, revision)
        ability = _pick("Способность для назначения", names, prefix+"ability")
        choices = {key: label for key, label in labels.items()
                   if ability not in actors[key].get(a.OWNER_STATE, {}).get("abilities", {})}
        selected = _many("Кому назначить", choices, prefix+"owners:"+ability)
        if _button("Назначить выбранным", key=prefix+"assign", disabled=not selected or seen != revision):
            _commit(write, prefix, seen, a.assign_abilities, selected, ability, campaign_id=campaign_id)

    ident = _pick("Персонаж", labels, root+"owner")
    actor = actors[ident]
    prefix = f"{root}owner:{ident}:"
    seen = _form_revision(prefix, revision)
    state = actor.get(a.OWNER_STATE, {})
    balances = state.get("resources", {})
    choices = {key: label for key, label in resource_names.items() if key not in balances}
    if choices and not locked:
        resource = _pick("Ресурс для назначения", choices, prefix+"resource-choice")
        if _button("Назначить ресурс", key=prefix+"resource-assign", disabled=seen != revision):
            _commit(write, prefix, seen, a.assign_resource, ident, resource, campaign_id=campaign_id)
    level = (actor.get("sheet_profile") or actor).get("level", 1)
    for key, record in balances.items():
        definition = resources[key]
        base_maximum = a.resource_maximum(definition, record, level)
        maximum = a.effective_resource_maximum(definition, record, level, actor, key)
        row = prefix+"resource:"+key+":"
        with st.expander(f"{resource_names[key]} · {record['current']}/{maximum}"):
            if not locked:
                use_override = _input(st.checkbox, "Личный максимум", value="maximum" in record, key=row+"use-maximum")
                cap = _count("Личный максимум · значение", row+"maximum", base_maximum, maximum=10**12) if use_override else None
                current = _count("Текущий запас", row+"current", record["current"], maximum=10**12)
                if _button("Скорректировать без событий", key=row+"set", disabled=seen != revision):
                    _commit(write, prefix, seen, a.set_resource, ident, key, current=current, maximum=cap,
                            use_definition_maximum=not use_override, campaign_id=campaign_id)
            delta = _input(st.number_input, "Игровое изменение запаса", value=0, step=1, key=row+"delta")
            if _button("Применить игровое изменение", key=row+"play", disabled=not delta or seen != revision):
                _commit(game_write, prefix, seen, runtime.change_resource_saved, ident, key, delta)
    for key, current in state.get("abilities", {}).items():
        definition = definitions[key]
        row = prefix+"ability:"+key+":"
        with st.expander(names[key]):
            _summary(definition, names, resource_names, level=level, overrides=current["overrides"])
            _state_line(definition, current)
            if locked:
                continue
            enabled = _input(st.checkbox, "Включена у персонажа", value=current["enabled"], key=row+"enabled")
            overrides = {}
            for index, effect in enumerate(definition["effects"], 1):
                if "value" not in effect or effect.get("weapon"):
                    continue
                effect_id = effect["id"]
                if _input(st.checkbox, f"Переопределить эффект {index}", value=effect_id in current["overrides"], key=row+effect_id):
                    overrides[effect_id] = _input(st.number_input, f"Значение эффекта {index}",
                        value=float(current["overrides"].get(effect_id, effect["value"])), key=row+effect_id+":value")
            if _button("Сохранить параметры персонажа", key=row+"set", disabled=seen != revision):
                _commit(write, prefix, seen, a.configure_ability, ident, key, enabled=enabled,
                        overrides=overrides, campaign_id=campaign_id)
            if _button("Отозвать назначение", key=row+"revoke", disabled=seen != revision):
                _commit(write, prefix, seen, a.revoke_ability, ident, key, campaign_id=campaign_id)


def render_gm(data, identity, campaign_id, revision, write, game_write):
    catalog = a.list_definitions(data, identity)
    root = f"{EDIT_PREFIX}{campaign_id}:"
    st.title("Способности")
    sections = ("Способности", "Ресурсы", "Назначения")
    key = root+"section"
    section = st.radio("Раздел конструктора", sections, index=sections.index(_saved(key, sections[0])),
                       horizontal=True, key=key, **_track(key))
    if data["combat_active"] and section != "Назначения":
        st.info("Редактирование определений доступно после боя.")
    elif section == "Способности":
        _definition_editor(data, identity, catalog, root, revision, write)
    elif section == "Ресурсы":
        _resource_editor(data, identity, catalog, root, revision, write)
    else:
        _assignments(data, catalog, campaign_id, root, revision, write, game_write)


def _state_line(definition, current):
    active = definition["enabled"] and current["enabled"]
    charges = f"{current['charges_left']}/{definition['charges']}" if definition["charges"] else "без ограничения"
    st.caption(f"{'Включена' if active else 'Отключена'} · Перезарядка: {current['cooldown_left']} · Заряды: {charges}")


def _condition_uses_target(node):
    if node is None:
        return False
    if "actor" in node:
        return node["actor"] == "target"
    return any(_condition_uses_target(row) for group in GROUPS for row in node.get(group, ()))


def render_sheet(data, identity, character_id, token, campaign_id, revision, write):
    require_character(data, identity, character_id)
    if character_bindings(data).get(token) != character_id:
        raise ValueError("Лист персонажа изменился")
    actor = participant(data, token)
    state = actor.get(a.OWNER_STATE, {})
    catalog = data.get(a.COMPONENT, {})
    definitions = catalog.get("abilities", {})
    resources = catalog.get("resources", {})
    abilities = {ident: (source, entry) for source, ident, entry in runtime._sources(data, actor)}
    balances = {key: entry for key, entry in state.get("resources", {}).items()
                if runtime._balance(data, actor, key) is not None}
    native_ids = {item["id"] for item in actor.get("effects", ())}
    effects = [row for row in actor.get(runtime.TIMED, ())
               if "native" not in row or row["native"] in native_ids]
    if not abilities and not balances and not effects:
        st.info("Пользовательские способности и ресурсы пока не назначены.")
        return
    # The visible sheet derives labels from definitions and never exposes other owners' balances.
    names, resource_names = _names(definitions), _names(resources)
    level = (actor.get("sheet_profile") or actor).get("level", 1)
    if balances:
        st.subheader("Личные ресурсы")
        for key, record in balances.items():
            st.write(f"{resource_names[key]} · {record['current']}/{a.effective_resource_maximum(resources[key], record, level, actor, key)}")
    if effects:
        st.subheader("Действующие пользовательские эффекты")
        for row in effects:
            left = f" · осталось: {row['left']}" if row["left"] else ""
            st.write(f"{OPERATIONS[row['kind']]} · {DURATIONS[row['duration']['unit']]}{left}")
    for key, (source, entry) in abilities.items():
        definition = definitions[key]
        with st.expander(names[key], expanded=definition["activation"] == "active"):
            if source:
                st.caption("От экипировки" if source.startswith("item:") else "Бонус комплекта")
            if definition["description"]:
                st.write(definition["description"])
            _summary(definition, names, resource_names, level=level, overrides=entry["overrides"])
            _state_line(definition, entry)
            if definition["activation"] != "active":
                st.caption("Срабатывает автоматически")
                continue
            prefix = f"abilityplay:{campaign_id}:{identity.controller_id}:{character_id}:{revision}:{key}:"
            needs_target = any(set([effect["target"]] if "target" in effect else definition["targets"]) &
                               {"target", "selected"} for effect in definition["effects"])
            target = None
            if needs_target or _condition_uses_target(definition["conditions"]):
                labels = _labels({target_token: target_actor["name"] for target_token, target_actor in participants(data)})
                target = _pick("Выберите цель", {None: "Цель не выбрана", **labels}, prefix+"target")
            problem = runtime.activation_problem(data, identity, character_id, key, target=target)
            if problem:
                st.caption(problem)
            if _button("Активировать · "+names[key], key=prefix+"activate", disabled=bool(problem)):
                try:
                    applied, _ = write(runtime.activate_saved, identity, revision, character_id, key, target=target)
                except StaleState:
                    st.error("Кампания изменилась. Обновите лист перед повторной попыткой.")
                except (ValueError, OSError) as exc:
                    st.error(str(exc))
                else:
                    if applied:
                        st.rerun()
                    st.info("Способность не сработала по проверке вероятности.")
