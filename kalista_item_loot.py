"""Campaign reward tables and persisted, single-use distribution drafts."""
from collections import Counter
from copy import deepcopy
from random import choices, randint
from uuid import NAMESPACE_URL, uuid4, uuid5

import kalista_abilities as a
import kalista_items as items

KEY = "item_loot"
MAX_UNITS = 100


def catalog(data):
    return data.get(KEY, dict(version=1, tables={}, drafts={}, enemies={}, scenes={}))


def _edit(data):
    return data.setdefault(KEY, catalog(data))


def _table(data, row):
    a._object(row, {"name", "rolls", "empty_weight", "entries"}, "Таблица добычи")
    a._text(row["name"], "Название таблицы", required=True)
    a._integer(row["rolls"], "Количество бросков", 0, 20)
    a._integer(row["empty_weight"], "Вес пустого результата", 0, 10000)
    a._sequence(row["entries"], "Награды")
    maximums = {True: [], False: []}
    for entry in row["entries"]:
        a._object(entry, {"item", "minimum", "maximum", "weight", "guaranteed"}, "Награда")
        a._reference(entry["item"], items._catalog(data)["templates"], "Предмет добычи")
        a._integer(entry["minimum"], "Минимальное количество", 1, MAX_UNITS)
        a._integer(entry["maximum"], "Максимальное количество", entry["minimum"], MAX_UNITS)
        a._boolean(entry["guaranteed"], "Гарантированная награда")
        a._integer(entry["weight"], "Вес награды", 0 if entry["guaranteed"] else 1,
                   0 if entry["guaranteed"] else 10000)
        maximums[entry["guaranteed"]].append(entry["maximum"])
    if row["rolls"] and not (maximums[False] or row["empty_weight"]):
        raise ValueError("Для случайного броска укажите награду или вес пустого результата")
    if sum(maximums[True]) + row["rolls"] * max(maximums[False], default=0) > MAX_UNITS:
        raise ValueError(f"Таблица может выдать максимум {MAX_UNITS} единиц")


def _result(data, rows):
    a._object(rows, (), "Результат броска", items._catalog(data)["templates"])
    for quantity in rows.values():
        a._integer(quantity, "Количество добычи", 1, MAX_UNITS)
    if sum(rows.values()) > MAX_UNITS:
        raise ValueError(f"Суммарное количество добычи превышает {MAX_UNITS}")


def validate(data):
    if KEY not in data:
        return
    component = catalog(data)
    a._object(component, {"version", "tables", "drafts", "enemies", "scenes"}, "Таблицы добычи")
    a._integer(component["version"], "Версия таблиц добычи", 1, 1)
    tables = a._mapping(component["tables"], "Таблицы добычи")
    for row in tables.values():
        _table(data, row)
    for key in ("enemies", "scenes"):
        for table in a._mapping(component[key], "Привязки таблиц").values():
            a._reference(table, tables, "Таблица добычи")
    pending_gear = set()
    for draft in a._mapping(component["drafts"], "Черновики добычи").values():
        a._object(draft, {"table", "status", "rows"}, "Черновик добычи", {"currency", "equipment"})
        if draft["table"] is not None:
            a._reference(draft["table"], tables, "Таблица добычи")
        elif not draft.get("currency") and not draft.get("equipment"):
            raise ValueError("В черновике добычи нет таблицы или валюты")
        if "currency" in draft:
            from kalista_enemy_templates import _currency

            _currency(draft["currency"])
        a._choice(draft["status"], {"pending", "issued", "discarded"}, "Состояние добычи")
        _result(data, draft["rows"])
        if "equipment" in draft:
            from kalista_enemy_drops import pending_items

            gear = draft["equipment"]
            a._object(gear, {"enemy", "ids", "transferred"}, "Выпавшая экипировка")
            a._integer(gear["enemy"], "ID павшего противника", 1)
            a._sequence(gear["ids"], "ID экипировки", nonempty=True)
            for ident in gear["ids"]:
                a._id(ident, "ID добычи")
            items._refs(gear["transferred"], gear["ids"], "Переданные экземпляры")
            if len(gear["ids"]) != len(set(gear["ids"])):
                raise ValueError("Повторяется ID выпавшего предмета")
            if draft["status"] == "pending":
                if gear["transferred"] or set(pending_items(data, draft)) != set(gear["ids"]):
                    raise ValueError("Утрачен экземпляр ожидающей добычи")
                if pending_gear.intersection(gear["ids"]):
                    raise ValueError("Один экземпляр указан в нескольких черновиках добычи")
                pending_gear.update(gear["ids"])



def put_table(data, identity, record, *, table_id=None):
    a._gm(identity)
    items._outside(data)
    _table(data, record)
    if table_id is not None:
        a._reference(table_id, catalog(data)["tables"], "Таблица добычи")
    ident = table_id or uuid4().hex
    _edit(data)["tables"][ident] = deepcopy(record)
    return ident


def binding_group(kind):
    return "enemies" if kind == "templates" else kind


def bind_table(data, identity, kind, target, table):
    a._gm(identity)
    items._outside(data)
    if target not in reward_targets(data, kind):
        raise ValueError("Источник награды не найден")
    if table is not None:
        a._reference(table, catalog(data)["tables"], "Таблица добычи")
        _edit(data)[binding_group(kind)][target] = table
    elif KEY in data:
        data[KEY][binding_group(kind)].pop(target, None)


def scene_key(scenario_id, scene_id):
    return uuid5(NAMESPACE_URL, f"{scenario_id}/{scene_id}").hex


def bind_spawn(data, scenario_id, template, enemy_id):
    table = catalog(data)["enemies"].get(scene_key(scenario_id, template))
    if table is not None:
        data[KEY]["enemies"][str(enemy_id)] = table


def reward_targets(data, kind):
    if kind == "enemies":
        return {str(enemy["id"]): enemy["name"] for enemy in data["enemies"]}
    if kind in {"scenes", "templates"}:
        scenario = data.get("scenario") or {}
        return {scene_key(scenario["id"], ident): row["name"]
                for ident, row in scenario.get("scenes" if kind == "scenes" else "enemies", {}).items()}
    raise ValueError("Неизвестный вид награды")


def _queue(data, table, source, *, currency=None, equipment=None):
    if source in catalog(data)["drafts"]:
        return source
    row = catalog(data)["tables"][table] if table is not None else {"entries": [], "rolls": 0, "empty_weight": 0}
    guaranteed = [entry for entry in row["entries"] if entry["guaranteed"]]
    pool = [entry for entry in row["entries"] if not entry["guaranteed"]]
    weights = [entry["weight"] for entry in pool] + [row["empty_weight"]]
    drawn = choices(pool + [None], weights=weights, k=row["rolls"]) if row["rolls"] else []
    totals = Counter()
    for entry in guaranteed + drawn:
        if entry is not None:
            totals[entry["item"]] += randint(entry["minimum"], entry["maximum"])
    draft = dict(table=table, status="pending", rows=dict(totals))
    if equipment:
        draft["equipment"] = equipment
    if currency:
        draft["currency"] = deepcopy(currency)
    _edit(data)["drafts"][source] = draft
    return source


def roll_table(data, identity, table):
    a._gm(identity)
    a._reference(table, catalog(data)["tables"], "Таблица добычи")
    return _queue(data, table, uuid4().hex)


def queue_reward(data, kind, target, source):
    table = catalog(data)[kind].get(target)
    if table is not None:
        _queue(data, table, source)


def resolve(data, identity, source, *, recipient=None, rows=None, currency=None, equipment=None):
    a._gm(identity)
    draft = catalog(data)["drafts"].get(source)
    if not draft or draft["status"] != "pending":
        raise ValueError("Результат уже обработан или отсутствует")
    if recipient is None:
        draft["status"] = "discarded"
        return
    rows = draft["rows"] if rows is None else rows
    _result(data, rows)
    candidate = deepcopy(data)
    items.grant_items(candidate, identity, [recipient], rows)
    record = catalog(candidate)["drafts"][source]
    if "equipment" in record or equipment:
        from kalista_enemy_drops import transfer

        selected = record["equipment"]["ids"] if equipment is None else equipment
        if isinstance(selected, dict):
            assignments = {}
            for ident, owner in selected.items():
                a._id(owner, "Получатель экземпляра")
                assignments.setdefault(owner, []).append(ident)
            for owner, identifiers in assignments.items():
                transfer(candidate, record, identifiers, owner)
        else:
            transfer(candidate, record, selected, recipient)
    record.update(status="issued", rows=deepcopy(rows))
    if "currency" in draft or currency is not None:
        from kalista_enemy_templates import _currency

        amount = draft.get("currency", {}) if currency is None else currency
        _currency(amount)
        actor = items._sheet(candidate, recipient)
        purse = actor["sheet_profile"]["currency"] if actor.get("sheet_profile") else actor
        for key, value in amount.items():
            purse[key] += value
        record["currency"] = deepcopy(amount) or dict.fromkeys(draft.get("currency", {"gold": 0}), 0)
    items._publish(data, candidate)
