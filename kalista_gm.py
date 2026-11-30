"""Revision-bound operations for the game master's workspace."""
from copy import deepcopy
from datetime import datetime
from uuid import uuid4

import kalista_abilities as a
import kalista_ability_runtime as runtime
import kalista_economy as economy
import kalista_engine as engine
import kalista_world as world
from kalista_characters import character_bindings
from kalista_storage import (StaleState, create_snapshot, read_state, restore_backup, restore_snapshot,
                             undo_state, write_state)

JOURNAL = "gm_operations"
JOURNAL_LIMIT = 100


def _gm(identity):
    from kalista_auth import Identity

    if not isinstance(identity, Identity) or (identity.role, identity.controller_id) != ("gm", "gm"):
        raise ValueError("Операция доступна только ведущему")


def validate_journal(rows):
    a._sequence(rows, "Журнал ведущего")
    if len(rows) > JOURNAL_LIMIT:
        raise ValueError("Превышен размер журнала ведущего")
    for row in rows:
        a._object(row, {"type", "objects", "changes", "reason", "time", "initiator"}, "Запись ведущего")
        a._text(row["type"], "Операция", required=True)
        a._text(row["reason"], "Причина")
        a._integer(row["time"], "Игровое время")
        a._choice(row["initiator"], {"gm"}, "Инициатор")
        a._sequence(row["objects"], "Затронутые объекты")
        a._sequence(row["changes"], "Изменения")
        for value in [*row["objects"], *row["changes"]]:
            a._text(value, "Запись ведущего")


def _record(data, identity, operation, objects, changes, reason):
    row = dict(type=operation, objects=objects, changes=changes, reason=reason,
               time=world.model(data)["time"], initiator=identity.controller_id)
    data[JOURNAL] = [row, *data.get(JOURNAL, [])][:JOURNAL_LIMIT]


def _progress(data, actor, token, field, value):
    from kalista_items import _refresh
    from kalista_progression import MAX_LEVEL, xp_needed
    from kalista_skills import _entries, budget, level as skill_level, sync_actor

    world._outside(data)
    profile = actor.get("sheet_profile") or actor
    if field == "skill_points":
        before = actor["skill_points"]
        actor["skill_budget_adjustment"] = budget(actor) - skill_level(actor)//4 + value - before
    else:
        if "level" not in profile or "xp" not in profile:
            raise ValueError("У участника нет профиля развития")
        before = profile[field]
        if field == "level":
            xp_needed(value)
        profile[field] = value
        xp_needed(profile["level"])
        level = profile["level"]
        if field == "xp" and "xp_known" in profile:
            profile["xp_known"] = True
        if level == MAX_LEVEL and field == "level":
            profile["xp"] = 0
        if profile["xp"] and profile["xp"] >= xp_needed(level):
            raise ValueError("Опыт выходит за пределы уровня. Для повышения уровня выдайте опыт наградой")
        _refresh(data, actor, token)
    sync_actor(actor, _entries(token, actor))
    return before, actor[field] if field == "skill_points" else profile[field]


FIELDS = {"hp": "HP", "mana": "Мана", "xp": "Опыт уровня", "level": "Уровень",
          "skill_points": "Свободные очки навыков", "currency": "Валюта (медь)",
          "resource": "Запас ресурса", "initiative": "Инициатива"}


def correct(data, identity, tokens, field, value, *, reason, resource=None):
    _gm(identity)
    a._text(reason, "Причина корректировки", required=True)
    a._integer(value, "Новое значение")
    a._choice(field, FIELDS, "Изменяемый параметр")
    _targets(tokens)
    bindings = character_bindings(data)
    changes, names = [], []
    for token in tokens:
        actor = engine.participant(data, token)
        names.append(actor["name"])
        after = value
        if field in {"hp", "mana"}:
            key, cap = engine.hp_fields(actor) if field == "hp" else ("mana_current", "mana_max")
            if key not in actor or value > actor[cap]:
                raise ValueError(f"{actor['name']}: недопустимый запас ({FIELDS[field]})")
            before, actor[key] = actor[key], value
            if field == "hp" and data["combat_active"]:
                engine.refresh_turn_order(data)
        elif field == "initiative":
            before = data["initiative_overrides"].get(token, actor.get("initiative", 10))
            engine.set_initiative(data, token, value)
        elif field == "currency":
            from kalista_items import _sheet

            if token not in bindings:
                raise ValueError("Валюта доступна только персонажам кампании")
            before = economy.coins(economy._purse(_sheet(data, bindings[token])))
            economy.adjust_currency(data, identity, bindings[token], value, absolute=True, reason=reason)
        elif field == "resource":
            balance = actor.get(a.OWNER_STATE, {}).get("resources", {}).get(resource)
            if balance is None:
                raise ValueError(f"{actor['name']}: ресурс не назначен")
            definition = data[a.COMPONENT]["resources"][resource]
            maximum = a.effective_resource_maximum(definition, balance, runtime._profile(actor).get("level", 1),
                                                    actor, resource)
            a._integer(value, definition["name"], 0, maximum)
            before, balance["current"] = balance["current"], value
        else:
            if token not in bindings:
                raise ValueError("Развитие доступно только персонажам кампании")
            before, after = _progress(data, actor, token, field, value)
        if before != after:
            if field == "currency":
                changes.append(_finance_reference(data))
            else:
                changes.append(f"{actor['name']} · {FIELDS[field]} · {before} → {after}")
    if not changes:
        raise ValueError("Значения не изменились")
    _record(data, identity, "Корректировка", names, changes, "" if field == "currency" else reason)


def _targets(tokens):
    a._sequence(tokens, "Выбранные участники")
    if not tokens or any(not isinstance(token, str) for token in tokens) or len(tokens) != len(set(tokens)):
        raise ValueError("Выберите разных участников")


def grant(data, identity, recipients, reward, *, reason):
    _gm(identity)
    world._outside(data)
    _targets(recipients)
    a._text(reason, "Причина выдачи", required=True)
    if not any(reward.values()):
        raise ValueError("Укажите состав награды")
    names = [data["characters"][key]["name"] for key in recipients if key in data["characters"]]
    if len(names) != len(recipients):
        raise ValueError("Получатель отсутствует в кампании")
    world.grant_rewards(data, identity, recipients, reward, reason)
    _record(data, identity, "Комплексная награда", names, reward_summary(data, reward), reason)


def reward_summary(data, reward):
    from kalista_items import _catalog
    from kalista_item_loot import catalog

    definitions = a._catalog(data)
    rows = []
    for field, label in (("xp", "Опыт"), ("currency", "Монеты в меди")):
        if reward.get(field):
            rows.append(f"{label} · {reward[field]}")
    for field, label, records in (
            ("items", "Предмет", _catalog(data)["templates"]),
            ("abilities", "Способность", definitions["abilities"]),
            ("resources", "Ресурс", definitions["resources"]),
            ("loot", "Таблица добычи", catalog(data)["tables"]),
            ("locations", "Открыть локацию", world.model(data)["locations"]),
            ("scenes", "Открыть сцену", data.get("scenario", {}).get("scenes", {})),
            ("memberships", "Членство", economy.component(data)["factions"])):
        for ident in reward.get(field, []):
            value = reward[field].get(ident) if isinstance(reward[field], dict) else None
            name = records.get(ident, {}).get("name", ident)
            rows.append(f"{label} · {name}" + (f" · {value}" if value is not None else ""))
    for ident, value in reward.get("reputation", {}).items():
        rows.append(f"Репутация · {economy._targets(data).get(ident, ident)} · {value:+d}")
    for ident, value in reward.get("flags", {}).items():
        rows.append(f"Флаг · {ident} → {value}")
    return rows


def game_action(data, identity, token, operation, amount, *, damage_type="Физический", resource=None):
    _gm(identity)
    engine.participant(data, token)
    if operation == "resource":
        character = character_bindings(data).get(token)
        if character is None:
            raise ValueError("Игровое изменение ресурса доступно персонажу кампании")
        return runtime._gm_resource_change(data, identity, character, resource, amount)
    a._integer(amount, "Величина", 1)
    if operation == "damage":
        a._choice(damage_type, engine.DAMAGE_TYPES, "Тип урона")
        result = runtime.gm_damage(data, token, amount, damage_type)
        label = engine.damage_message(engine.participant(data, token)["name"], result)
    elif operation == "heal":
        result = runtime.gm_heal(data, token, amount)
        label = f"{engine.participant(data, token)['name']} +{result['restored']} HP"
    elif operation == "mana":
        if "mana_current" not in engine.participant(data, token):
            raise ValueError("У участника нет запаса маны")
        result = runtime.gm_mana(data, token, amount)
        label = f"{engine.participant(data, token)['name']} +{result} MP"
    else:
        raise ValueError("Неизвестное игровое действие")
    data["combat_log"] = [f"[{datetime.now():%H:%M:%S}] Ведущий · {label}", *data["combat_log"]][:80]
    return result


def recharge(data, identity, token, *, cooldown, charges, reason):
    _gm(identity)
    a._text(reason, "Причина корректировки", required=True)
    a._boolean(cooldown, "Перезарядки")
    a._boolean(charges, "Заряды")
    actor = engine.participant(data, token)
    changes = []
    for record in [*actor.get("spells", ()), *actor.get("actions", ())]:
        key = "cd_left" if "cd_left" in record else "cooldown_left"
        if cooldown and record.get(key):
            changes.append(f"{record['name']} · перезарядка {record[key]} → 0")
            record[key] = 0
        capacity = record.get("charges_max", 0)
        if charges and capacity and record["charges_left"] < capacity:
            changes.append(f"{record['name']} · заряды {record['charges_left']} → {capacity}")
            record["charges_left"] = capacity
    definitions = a._catalog(data)["abilities"]
    for source, ident, state in runtime._sources(data, actor, inactive=True):
        definition = definitions[ident]
        label = f"{definition['name']} ({source})" if source else definition["name"]
        if cooldown and state["cooldown_left"]:
            changes.append(f"{label} · перезарядка {state['cooldown_left']} → 0")
            state["cooldown_left"] = 0
        if charges and state["charges_left"] != definition["charges"]:
            changes.append(f"{label} · заряды {state['charges_left']} → {definition['charges']}")
            state["charges_left"] = definition["charges"]
    if not changes:
        raise ValueError("Нет запасов или перезарядок для восстановления")
    _record(data, identity, "Перезарядки и заряды", [actor["name"]], changes, reason)


def effect_rows(data, actor):
    timed = actor.get(runtime.TIMED, [])
    linked = {row["native"] for row in timed if "native" in row}
    result = {("native", row["id"]): (row["name"], row.get("source", ""), engine.effect_lifetime(row))
              for row in actor.get("effects", []) if row["id"] not in linked}
    definitions = a._catalog(data)["abilities"]
    for index, row in enumerate(timed):
        origin = engine.participant_label(data, row["owner"]) if not row["owner"].startswith("enemy:") else row["owner"]
        origin += " · " + definitions[row["ability"]]["name"]
        if row.get("item_source"):
            origin += " · " + row["item_source"]
        duration = row["duration"]
        unit = duration["unit"]
        clock = {"rounds": "Раунды", "personal_turns": "Ходы цели", "permanent": "Бессрочно"}.get(unit)
        if clock is None:
            clock = "До события · " + duration.get("event", unit)
        if row["left"]:
            clock += f" · {row['left']}"
        if duration.get("end_on_rest"):
            clock += " · до отдыха"
        if unit != "permanent" and not duration.get("keep_after_combat"):
            clock += " · до конца боя"
        result["timed", index] = (row["effect"], origin, clock)
    return result


def edit_effect(data, identity, token, operation, *, reason, selector=None, effect=None, duration=None, stacks=None):
    _gm(identity)
    a._text(reason, "Причина корректировки", required=True)
    actor = engine.participant(data, token)
    if operation == "add":
        a._object(effect, {"kind", "name", "value", "element", "duration"}, "Эффект ведущего")
        entry = engine.add_effect(actor, {**effect, "source": "Ведущий"}, data["round"], stack=True)
        if entry is None:
            raise ValueError("Участник невосприимчив к эффекту")
        changes = [f"Наложен · {entry['name']} · {engine.effect_lifetime(entry)}"]
    else:
        a._choice(operation, {"remove", "modify"}, "Правка эффекта")
        if selector not in effect_rows(data, actor):
            raise ValueError("Эффект больше не существует")
        kind, ident = selector
        if stacks is not None:
            a._integer(stacks, "Число стаков", 1)
        if kind == "native":
            native = next(row for row in actor["effects"] if row["id"] == ident)
            label = native["name"]
            before = engine.effect_lifetime(native)
            if operation == "remove":
                actor["effects"].remove(native)
            else:
                native["duration"] = duration
                engine.validate_effect(native)
        else:
            row = actor[runtime.TIMED][ident]
            label = row["effect"]
            before = f"{row['left']} · {row['duration']['unit']}"
            if operation == "remove":
                runtime._remove(data, token, row)
            else:
                if duration is not None:
                    a._integer(duration, "Остаток", 1, row["duration"].get("count", 0))
                    row["left"] = duration
                if stacks is not None:
                    _edit_stacks(data, token, row, stacks)
        changes = [f"Снят · {label} · {before}" if operation == "remove"
                   else f"{label} · {before} → длительность {duration or 'по правилу'}"
                        + (f" · стаков {stacks}" if stacks is not None else "")]
    _record(data, identity, "Эффекты", [actor["name"]], changes, reason)


def _stack_matches(actor, row):
    keys = ("owner", "ability", "effect", "item_source")
    return [entry for entry in actor[runtime.TIMED]
            if all(row.get(key) == entry.get(key) for key in keys)]


def _edit_stacks(data, token, row, count):
    actor = engine.participant(data, token)
    matches = _stack_matches(actor, row)
    definition = data[a.COMPONENT]["abilities"][row["ability"]]
    spec = next((entry for entry in definition["effects"] if entry["id"] == row["effect"]), None)
    if spec is None:
        raise ValueError("Нет актуального определения стака")
    a._integer(count, "Число стаков", 1, spec.get("stacking", {}).get("limit", 1))
    for entry in [entry for entry in matches if entry is not row][count-1:]:
        runtime._remove(data, token, entry)
    for _ in range(max(0, count-len(matches))):
        entry = deepcopy(row)
        if "native" in entry:
            native = next(effect for effect in actor["effects"] if effect["id"] == entry["native"])
            new_native = {**native, "id": uuid4().hex}
            actor["effects"].append(new_native)
            entry["native"] = new_native["id"]
        actor[runtime.TIMED].append(entry)


def _finance_reference(data):
    history = economy.component(data)["history"]
    return f"Экономика · запись №{len(history)}"


def social(data, identity, character, kind, target, value, *, reason):
    _gm(identity)
    if kind == "reputation":
        economy.adjust_reputation(data, identity, target, value, character=character, absolute=True, reason=reason)
    elif kind == "membership":
        economy.membership(data, identity, character, target, value, reason=reason, override=True)
    else:
        raise ValueError("Неизвестное изменение отношений")
    labels = {"reputation": "Репутация", "membership": "Членство"}
    _record(data, identity, labels[kind], [data["characters"][character]["name"]], [_finance_reference(data)], "")


def world_action(data, identity, operation, *args, **kwargs):
    _gm(identity)
    if operation == "time":
        before = world.model(data)["time"]
        world.set_time(data, identity, *args, **kwargs)
        _record(data, identity, "Календарь", [], [f"Минуты · {before} → {world.model(data)['time']}"], "")
    else:
        raise ValueError("Неизвестное действие мира")


def write_operation(path, identity, expected_revision, operation, *args, **kwargs):
    _gm(identity)
    saved, revision = read_state(path)
    if revision != expected_revision:
        raise StaleState("Кампания изменилась. Обновите форму панели")
    if operation == "snapshot":
        return create_snapshot(path, expected_revision=revision), revision
    if operation in {"restore", "backup", "undo"}:
        if kwargs.pop("confirmed", False) is not True:
            raise ValueError("Подтвердите восстановление или отмену")
        if operation == "undo":
            return undo_state(path, revision, engine.migrate_save)
        restored = (restore_snapshot(path, *args, revision, engine.migrate_save) if operation == "restore"
                    else restore_backup(path, revision, engine.migrate_save))
        return restored, read_state(path)[1]
    actions = {"correct": correct, "grant": grant, "game": game_action, "recharge": recharge,
               "effect": edit_effect, "world": world_action, "social": social}
    a._choice(operation, actions, "Операция панели")
    data = engine.migrate_save(engine.DEFAULT if saved is None else saved)
    result = actions[operation](data, identity, *args, **kwargs)
    engine.validate_current_save(data)
    return result, write_state(path, data, revision, engine.migrate_save)
