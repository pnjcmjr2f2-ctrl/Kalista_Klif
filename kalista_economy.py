"""Optional campaign trade, factions and reputation, in schema 34."""
from copy import deepcopy
from decimal import Decimal, ROUND_HALF_UP
from random import Random
from uuid import uuid4

import kalista_abilities as a
import kalista_engine as e
import kalista_items as items
from kalista_auth import Identity, require_character
from kalista_characters import HERO_ID, character_bindings, equipment_owner
from kalista_rarity import RARITIES
from kalista_storage import StaleState, read_state, write_state

KEY = "economy"
COINS = {"gold": 100, "silver": 10, "copper": 1}
MAX_MONEY = 10**12
SERVICES = {"heal": "Лечение", "mana": "Восстановление маны", "resource": "Восстановление уникального ресурса", "rest": "Отдых и проживание",
            "repair": "Ремонт", "upgrade": "Улучшение экипировки", "training": "Обучение",
            "transport": "Транспорт", "other": "Прочая услуга"}
BUILT_IN_COSTS = ("rarity", "level", "improvement")
DEFAULT_TIERS = [(-100, "Враждебность"), (-30, "Недоверие"), (0, "Нейтральное отношение"),
                 (20, "Дружелюбие"), (50, "Уважение"), (80, "Почитание")]


def component(data):
    return data.get(KEY, dict(version=1, clock=0, settings={}, regions={}, merchants={}, factions={},
                              reputation={}, party={}, memberships={}, links={}, history=[], claims=[]))


def _edit(data):
    return data.setdefault(KEY, component(data))


def _token(data, identity, character):
    if not isinstance(identity, Identity) or (identity.role == "gm" and identity.controller_id != "gm"):
        raise ValueError("Требуется авторизация")
    require_character(data, identity, character)
    return next(token for token, key in character_bindings(data).items() if key == character)


def _outside(data):
    if data["schema_version"] != 34 or data["combat_active"]:
        raise ValueError("Торговля и настройка экономики доступны вне боя в схеме 34")


def _purse(actor):
    return actor if items._hero(actor) else actor["sheet_profile"]["currency"]


def coins(purse):
    return sum(purse.get(name, 0)*factor for name, factor in COINS.items())


def _set_coins(actor, amount):
    a._integer(amount, "Запас валюты в меди", 0, MAX_MONEY)
    purse = _purse(actor)
    for field, factor in COINS.items():
        purse[field], amount = divmod(amount, factor)


def _log(data, kind, *, reason, **details):
    a._text(reason, "Причина операции", required=True)
    state = _edit(data)
    state["history"].append(dict(kind=kind, clock=state["clock"], reason=reason, **details))


def _factor(value, label):
    a._number(value, label, 0, 100)


def _multipliers(row):
    a._object(row, (), "Коэффициенты цены", {"all", "categories", "rarities", "items", "level", "improvement"})
    for name in ("all", "level", "improvement"):
        if name in row:
            _factor(row[name], name)
    for field, keys in (("categories", items.CATEGORIES), ("rarities", RARITIES)):
        factors = row.get(field, {})
        a._object(factors, (), "Группа коэффициентов", keys)
        for result in factors.values():
            _factor(result, "Коэффициент группы")
    for result in a._mapping(row.get("items", {}), "Цены по шаблонам").values():
        _factor(result, "Коэффициент шаблона")


def _targets(data):
    state = component(data)
    return {**{f"npc:{row['id']}": row["name"] for row in data["npcs"]},
            **{f"faction:{key}": row["name"] for key, row in state["factions"].items()},
            **{f"region:{key}": row["name"] for key, row in state["regions"].items()}}


def reputation(data, character, target, *, party=False):
    state = component(data)
    low, high = (state["settings"].get(key, default) for key, default in (("minimum", -100), ("maximum", 100)))
    scores = state["party"] if party else state["reputation"].get(character, {})
    return scores.get(target, min(high, max(low, 0)))


def allows(data, character, rule):
    if not rule:
        return True
    party = rule.get("party", False)
    if not party and character is None:
        return False
    value = reputation(data, character, rule["target"], party=party)
    return rule.get("min", -MAX_MONEY) <= value <= rule.get("max", MAX_MONEY)


def _gate(data, rule):
    a._object(rule, {"target"}, "Условие репутации", {"party", "min", "max"})
    a._reference(rule["target"], _targets(data), "Цель репутации")
    a._boolean(rule.get("party", False), "Репутация отряда")
    a._integer(rule.get("min", -MAX_MONEY), "Нижний порог", -MAX_MONEY, MAX_MONEY)
    a._integer(rule.get("max", MAX_MONEY), "Верхний порог", rule.get("min", -MAX_MONEY), MAX_MONEY)


def adjust_reputation(data, identity, target, change, *, character=None, absolute=False, reason):
    a._gm(identity)
    a._reference(target, _targets(data), "Цель репутации")
    if character is not None:
        a._reference(character, data["characters"], "Персонаж")
    a._integer(change, "Изменение репутации", -MAX_MONEY, MAX_MONEY)
    a._boolean(absolute, "Установить значение")
    a._text(reason, "Причина", required=True)
    state = _edit(data)
    scores = state["party"] if character is None else state["reputation"].setdefault(character, {})
    before = reputation(data, character, target, party=character is None)
    low = state["settings"].get("minimum", -100)
    high = state["settings"].get("maximum", 100)
    after = min(high, max(low, change if absolute else before+change))
    scores[target] = after
    _log(data, "reputation", reason=reason, character=character, target=target, before=before, after=after)


def adjust_currency(data, identity, character, amount, *, reason, absolute=False):
    a._gm(identity)
    actor = items._sheet(data, character)
    before = coins(_purse(actor))
    a._integer(amount, "Изменение валюты", -MAX_MONEY, MAX_MONEY)
    a._text(reason, "Причина", required=True)
    after = amount if absolute else before+amount
    _set_coins(actor, after)
    _log(data, "currency", reason=reason, character=character, before=before, after=after)


def membership(data, identity, character, faction, rank, *, reason, override=False):
    a._gm(identity)
    a._reference(character, data["characters"], "Персонаж")
    state = component(data)
    a._reference(faction, state["factions"], "Фракция")
    a._text(reason, "Причина", required=True)
    row = state["factions"][faction]
    if rank is not None:
        if rank and rank not in row.get("ranks", []):
            raise ValueError("Звание не предусмотрено фракцией")
        if not override and not allows(data, character, row.get("gate")):
            raise ValueError("Условие членства не выполнено")
    ranks = _edit(data)["memberships"].setdefault(character, {})
    previous = ranks.get(faction)
    if rank is None:
        ranks.pop(faction, None)
    else:
        ranks[faction] = rank
    _log(data, "membership", reason=reason, character=character, target=faction, before=previous, after=rank)
    if "world" in data and previous != rank:
        from kalista_world import log_auto

        log_auto(data, "membership", "Членство · "+row["name"], reason, participants=[character])


def _settings(data, row):
    a._object(row, (), "Настройки экономики", {"pricing", "price_basis", "minimum", "maximum", "tiers"})
    _multipliers(row.get("pricing", {}))
    for ident, factors in a._mapping(row.get("price_basis", {}), "Состав базовой цены").items():
        a._reference(ident, items._catalog(data)["templates"], "Шаблон базовой цены")
        _included(factors)
    low, high = row.get("minimum", -100), row.get("maximum", 100)
    a._integer(low, "Минимум репутации", -MAX_MONEY, MAX_MONEY)
    a._integer(high, "Максимум репутации", low, MAX_MONEY)
    last = low-1
    a._sequence(row.get("tiers", []), "Уровни отношений")
    for tier in row.get("tiers", []):
        a._object(tier, {"threshold", "name"}, "Уровень отношений")
        a._integer(tier["threshold"], "Порог", last+1, high)
        a._text(tier["name"], "Название отношения", required=True)
        last = tier["threshold"]


def _region(data, row):
    a._object(row, {"name"}, "Регион", {"description", "pricing", "public"})
    a._text(row["name"], "Название региона", required=True)
    a._text(row.get("description", ""), "Описание региона")
    a._boolean(row.get("public", True), "Открытый регион")
    _multipliers(row.get("pricing", {}))


def _faction(data, row):
    state = component(data)
    a._object(row, {"name"}, "Фракция", {"description", "type", "territory", "npcs", "relations", "ranks",
                                             "benefits", "restrictions", "gate", "public"})
    a._text(row["name"], "Название фракции", required=True)
    for key in ("description", "type", "territory", "benefits", "restrictions"):
        a._text(row.get(key, ""), key)
    a._boolean(row.get("public", True), "Открытая фракция")
    items._refs(row.get("npcs", []), {npc["id"] for npc in data["npcs"]}, "NPC фракции")
    for key, value in a._mapping(row.get("relations", {}), "Отношения фракций").items():
        a._reference(key, state["factions"], "Фракция отношений")
        a._text(value, "Отношение")
    a._sequence(row.get("ranks", []), "Звания")
    for rank in row.get("ranks", []):
        a._text(rank, "Звание", required=True)
    if "gate" in row:
        _gate(data, row["gate"])


def _included(values):
    a._sequence(values, "Коэффициенты в базовой цене")
    for key in values:
        a._choice(key, BUILT_IN_COSTS, "Уже учтённый коэффициент")
    if len(values) != len(set(values)):
        raise ValueError("Коэффициент базовой цены указан дважды")


def _line(data, row):
    a._object(row, {"qty"}, "Позиция ассортимента", {"template", "instance", "fixed", "hidden", "gate", "keep", "generated", "included"})
    _included(row.get("included", []))
    templates = items._catalog(data)["templates"]
    if ("template" in row) == ("instance" in row):
        raise ValueError("Выберите шаблон или выделенный экземпляр товара")
    if "template" in row:
        a._reference(row["template"], templates, "Шаблон товара")
    else:
        item = row["instance"]
        if not isinstance(item, dict):
            raise ValueError("Повреждён экземпляр")
        a._id(item.get("id"), "ID экземпляра")
        a._text(item.get("name"), "Название экземпляра", required=True)
        a._choice(item.get("rarity", "Обычный"), RARITIES, "Редкость")
        if item.get("equipped") or row["qty"] != item.get("qty", 1):
            raise ValueError("Неверное количество или состояние экземпляра")
        if items.INSTANCE in item:
            from kalista_growth import effective_item

            meta = item[items.INSTANCE]
            a._object(meta, {"template", "snapshot", "states", "overrides", "charges_left"}, "Состояние экземпляра")
            a._reference(meta["template"], templates, "Шаблон экземпляра")
            items._template(data, meta["snapshot"])
            spec = meta["snapshot"]
            items._validate_states(data, meta["states"])
            if set(items._use_ids(spec)) != set(meta["states"]) or spec["slot"] != item.get("slot", ""):
                raise ValueError("Свойства экземпляра расходятся с шаблоном")
            a._integer(meta["charges_left"], "Заряды товара", 0, spec["charges"])
            a._object(meta["overrides"], (), "Поправки экземпляра", spec["bonuses"])
            for value in meta["overrides"].values():
                a._number(value, "Поправка экземпляра")
            if "qty" in item:
                a._integer(item["qty"], "Количество экземпляра", 1, MAX_MONEY if spec["stackable"] else 1)
                if spec["charges"] and not meta["charges_left"]:
                    raise ValueError("Израсходованный экземпляр недоступен")
            if "growth" in item:
                effective_item(item)
        elif "qty" not in item:
            raise ValueError("Штатная экипировка без шаблона не является товаром")
        else:
            e.validate_item_use(item.get("use"))
    if row["qty"] is not None or "instance" in row:
        a._integer(row["qty"], "Запас товара", 0 if "instance" not in row else 1, MAX_MONEY)
    if "fixed" in row:
        a._integer(row["fixed"], "Фиксированная цена")
    for key in ("hidden", "keep", "generated"):
        a._boolean(row.get(key, False), key)
    if "gate" in row:
        _gate(data, row["gate"])


def _restock_rules(row):
    a._object(row, {"count"}, "Пополнение", {"period", "categories", "rarities", "min_level", "max_level", "budget"})
    a._integer(row["count"], "Число новых позиций", 0, 50)
    a._integer(row.get("period", 0), "Период пополнения")
    low = row.get("min_level", 1)
    a._integer(low, "Уровень от", 1, a.MAX_LEVEL)
    a._integer(row.get("max_level", a.MAX_LEVEL), "Уровень до", low, a.MAX_LEVEL)
    for key, choices in (("categories", items.CATEGORIES), ("rarities", RARITIES)):
        a._sequence(row.get(key, []), key)
        for value in row.get(key, []):
            a._choice(value, choices, key)
    if "budget" in row:
        a._integer(row["budget"], "Бюджет пополнения")


def _merchant(data, row):
    a._object(row, {"name", "stock"}, "Торговец", {"description", "region", "faction", "npc", "location",
              "scene", "specialization", "categories", "cash", "markup", "buyback", "discount",
              "gate", "adjustments", "services", "restock", "last", "restocks", "native_prices", "public"})
    a._text(row["name"], "Имя торговца", required=True)
    for field in ("description", "location", "specialization"):
        a._text(row.get(field, ""), field)
    state = component(data)
    for key, values in (("region", state["regions"]), ("faction", state["factions"]),
                        ("npc", {npc["id"] for npc in data["npcs"]}), ("scene", {scene["id"] for scene in data["scenes"]})):
        if key in row:
            a._reference(row[key], values, key)
    a._boolean(row.get("public", True), "Открытый торговец")
    for field in ("markup", "buyback", "discount"):
        _factor(row.get(field, 1), field)
    if row.get("cash") is not None:
        a._integer(row["cash"], "Кошелёк торговца")
    a._sequence(row.get("categories", []), "Покупаемые категории")
    for value in row.get("categories", []):
        a._choice(value, items.CATEGORIES, "Покупаемая категория")
    a._object(row.get("native_prices", {}), (), "Цены обычных вещей", items.CATEGORIES)
    for value in row.get("native_prices", {}).values():
        a._integer(value, "Цена обычной вещи")
    if "gate" in row:
        _gate(data, row["gate"])
    for item in a._mapping(row["stock"], "Ассортимент").values():
        _line(data, item)
    a._sequence(row.get("adjustments", []), "Поправки репутации")
    for adjustment in row.get("adjustments", []):
        a._object(adjustment, {"gate", "factor"}, "Поправка цены")
        _gate(data, adjustment["gate"])
        _factor(adjustment["factor"], "Поправка цены")
    for service in a._mapping(row.get("services", {}), "Услуги").values():
        a._object(service, {"name", "kind", "price"}, "Услуга", {"amount", "gate", "approval", "resource"})
        a._text(service["name"], "Название услуги", required=True)
        a._choice(service["kind"], SERVICES, "Вид услуги")
        a._integer(service["price"], "Цена услуги")
        a._integer(service.get("amount", 0), "Количество услуги")
        a._boolean(service.get("approval", False), "Подтверждение услуги")
        if service["kind"] == "resource":
            a._reference(service.get("resource"), items._abilities(data)["resources"], "Ресурс услуги")
        elif "resource" in service:
            raise ValueError("Ресурс допустим только для услуги восстановления")

        if "gate" in service:
            _gate(data, service["gate"])
    if "restock" in row:
        _restock_rules(row["restock"])
    a._integer(row.get("last", 0), "Последний период")
    a._integer(row.get("restocks", 0), "Обновления ассортимента")


def _link(data, row):
    a._object(row, {"event", "ref"}, "Репутационная связь", {"to", "gate", "character", "rewards"})
    a._choice(row["event"], {"quest", "scene", "transition"}, "Тип события")
    definition = data.get("scenario", {})
    kind = row["event"]
    records = definition.get("quests" if kind == "quest" else "scenes", {})
    a._reference(row["ref"], records, "Сценарное событие")
    if kind == "transition":
        a._reference(row.get("to"), {entry["to"] for entry in records[row["ref"]]["transitions"]}, "Переход")
    elif "to" in row:
        raise ValueError("Назначение можно указать только для перехода")
    if "character" in row:
        a._reference(row["character"], data["characters"], "Персонаж условия")
    if "gate" in row:
        _gate(data, row["gate"])
    a._sequence(row.get("rewards", []), "Репутационные награды")
    for reward in row.get("rewards", []):
        a._object(reward, {"target", "change"}, "Награда репутации", {"character"})
        a._reference(reward["target"], _targets(data), "Цель награды")
        a._integer(reward["change"], "Изменение", -MAX_MONEY, MAX_MONEY)
        if "character" in reward:
            a._reference(reward["character"], data["characters"], "Получатель награды")


def validate(data):
    state = component(data)
    a._object(state, set(component({})), "Экономика кампании")
    a._integer(state["version"], "Версия экономики", 1, 1)
    a._integer(state["clock"], "Игровой период")
    _settings(data, state["settings"])
    ids = {row["id"] for actor in data["characters"].values() for collection in ("equipment", "inventory")
           for row in items._rows(actor, collection) if "id" in row}
    ids.update(row["id"] for enemy in data["enemies"] + data.get("defeated_enemies", [])
               for collection in ("equipment", "inventory") for row in items._rows(enemy, collection) if "id" in row)
    for field, validator in (("regions", _region), ("factions", _faction), ("merchants", _merchant), ("links", _link)):
        for row in a._mapping(state[field], field).values():
            validator(data, row)
            if field == "merchants":
                for line in row["stock"].values():
                    if "instance" in line:
                        ident = line["instance"]["id"]
                        if ident in ids:
                            raise ValueError("Экземпляр товара уже принадлежит другому владельцу")
                        ids.add(ident)
    for field in ("reputation", "memberships"):
        for character in a._mapping(state[field], field):
            a._reference(character, data["characters"], "Персонаж")
    for scores in [state["party"], *state["reputation"].values()]:
        for key, value in a._mapping(scores, "Репутация").items():
            a._reference(key, _targets(data), "Цель репутации")
            a._integer(value, "Репутация", state["settings"].get("minimum", -100), state["settings"].get("maximum", 100))
    for ranks in state["memberships"].values():
        for key, rank in a._mapping(ranks, "Фракции персонажа").items():
            a._reference(key, state["factions"], "Фракция")
            if rank and rank not in state["factions"][key].get("ranks", []):
                raise ValueError("Неизвестное звание")
    for row in [state["settings"].get("pricing", {}),
                *(record.get("pricing", {}) for record in state["regions"].values())]:
        for key in row.get("items", {}):
            a._reference(key, items._catalog(data)["templates"], "Ценовой шаблон")
    a._sequence(state["history"], "Журнал экономики")
    requests = set()
    for row in state["history"]:
        a._object(row, {"kind", "clock", "reason"}, "Запись журнала",
                  {"character", "merchant", "request", "subject", "total", "quantity", "target", "before", "after", "status", "terms"})
        a._choice(row["kind"], {"buy", "sell", "service", "currency", "reputation", "membership", "approval"}, "Операция")
        a._integer(row["clock"], "Игровой период", 0, state["clock"])
        a._text(row["reason"], "Причина", required=True)
        if "request" in row:
            a._id(row["request"], "ID операции")
            if row["request"] in requests:
                raise ValueError("Повторяется ID сделки")
            requests.add(row["request"])
        if "status" in row:
            a._choice(row["status"], {"pending", "completed"}, "Статус услуги")
        if "terms" in row:
            a._object(row["terms"], {"kind"}, "Оплаченные условия", {"amount", "resource"})
            a._choice(row["terms"]["kind"], SERVICES, "Оплаченная услуга")
            a._integer(row["terms"].get("amount", 0), "Оплаченный объём")
            if "resource" in row["terms"]:
                a._reference(row["terms"]["resource"], items._abilities(data)["resources"], "Ресурс услуги")
        if row.get("status") == "pending" and (row["kind"] != "service" or "terms" not in row):
            raise ValueError("Ожидающая услуга без условий")

    a._sequence(state["claims"], "Выданные награды")
    for key in state["claims"]:
        a._id(key, "Событие награды")


def configure(data, identity, collection, record, *, ident=None, reason="Изменение кошелька торговца"):
    a._gm(identity)
    _outside(data)
    if collection not in {"settings", "regions", "factions", "merchants", "links"}:
        raise ValueError("Неизвестный раздел экономики")
    candidate = deepcopy(data)
    state = _edit(candidate)
    if collection == "settings":
        state["settings"] = deepcopy(record)
    else:
        ident = ident or uuid4().hex
        a._id(ident, "ID записи")
        previous = state[collection].get(ident)
        state[collection][ident] = deepcopy(record)
        if collection == "merchants" and (previous or {}).get("cash") != record.get("cash"):
            _log(candidate, "currency", reason=reason, merchant=ident, before=(previous or {}).get("cash"),
                 after=record.get("cash"))
    items._publish(data, candidate)
    return ident


def _product(data, line):
    if "template" in line:
        return items._catalog(data)["templates"][line["template"]], line["template"], {}
    instance = line["instance"]
    if items.INSTANCE in instance:
        meta = instance[items.INSTANCE]
        return meta["snapshot"], meta["template"], instance
    return {"name": instance["name"], "category": instance["type"],
            "rarity": instance.get("rarity", "Обычный")}, None, instance


def _price(data, character, merchant, line, *, selling=False, quantity=1):
    spec, template, instance = _product(data, line)
    if "fixed" in line:
        return dict(base=line["fixed"], factors=[], total=line["fixed"]*quantity, fixed=True)
    base = spec["price"]*COINS["gold"] if template else merchant.get("native_prices", {}).get(spec["category"])
    if base is None:
        raise ValueError("Торговец не назначил цену обычным предметам этой категории")
    facts = []
    rarity, category = spec["rarity"], spec["category"]
    level = max(spec.get("min_level", 1), instance.get("growth", {}).get("anchor_level", 1))
    improvement = instance.get("improvement_level", 0)
    state = component(data)
    region = state["regions"].get(merchant.get("region"), {})
    included = set(line.get("included", [])) | set(state["settings"].get("price_basis", {}).get(template, []))
    for label, rules in (("Кампания", state["settings"].get("pricing", {})),
                         ("Регион", region.get("pricing", {}))):
        for title, value in (("общий", rules.get("all", 1)),
                             ("категория", rules.get("categories", {}).get(category, 1)),
                             ("редкость", rules.get("rarities", {}).get(rarity, 1) if "rarity" not in included else 1),
                             ("шаблон", rules.get("items", {}).get(template, 1)),
                             ("уровень", Decimal(1)+Decimal(str(rules.get("level", 0)))*(level-1) if "level" not in included else 1),
                             ("улучшение", Decimal(1)+Decimal(str(rules.get("improvement", 0)))*improvement if "improvement" not in included else 1)):
            if value != 1:
                facts.append((f"{label} · {title}", Decimal(str(value))))
    merchant_factor = ("Выкуп", "buyback") if selling else ("Наценка", "markup")
    facts.append((merchant_factor[0], Decimal(str(merchant.get(merchant_factor[1], 1)))))
    if not selling:
        facts.append(("Скидка", Decimal(str(merchant.get("discount", 1)))))
        for row in merchant.get("adjustments", []):
            if allows(data, character, row["gate"]):
                facts.append(("Репутация", Decimal(str(row["factor"]))))
    total = Decimal(base)
    for _, factor in facts:
        total *= factor
    total = int((total*quantity).to_integral_value(rounding=ROUND_HALF_UP))
    a._integer(total, "Итоговая цена", 0, MAX_MONEY)
    return dict(base=base, factors=[(label, float(value)) for label, value in facts if value != 1],
                total=total, fixed=False)


def _shop(data, identity, character, merchant_id, override):
    _token(data, identity, character)
    if override:
        a._gm(identity)
    record = component(data)["merchants"].get(merchant_id)
    if not record or not override and (not record.get("public", True) or
            "scene" in record and record["scene"] != data["active_scene_id"] or
            not allows(data, character, record.get("gate"))):
        raise ValueError("Этот торговец сейчас недоступен")
    return record


def _available(data, character, row, override):
    return override or (not row.get("hidden") or bool(row.get("gate"))) and allows(data, character, row.get("gate"))


def _sellable(actor):
    inventory = items._rows(actor, "inventory")
    for index, item in enumerate(inventory):
        if item.get("qty", 0) > 0:
            yield "inventory:"+str(index), item, inventory
    reserve = actor.get("equipment_reserve", []) if items._hero(actor) else actor["sheet_profile"]["equipment"]
    for item in reserve:
        if items.INSTANCE in item and not item.get("equipped"):
            yield "gear:"+item["id"], item, reserve


def shop_view(data, identity, character, *, override=False):
    _token(data, identity, character)
    if override:
        a._gm(identity)
    actor = items._sheet(data, character)
    result = []
    for key in component(data)["merchants"]:
        try:
            row = _shop(data, identity, character, key, override)
        except ValueError:
            continue
        lines = {}
        for ident, line in row["stock"].items():
            if _available(data, character, line, override) and line["qty"] != 0:
                spec, _, instance = _product(data, line)
                lines[ident] = dict(name=instance.get("name", spec["name"]), qty=line["qty"],
                                    exact=bool(instance), indivisible=bool(instance.get("slot")),
                                    rarity=spec["rarity"], min_level=spec.get("min_level", 1),
                                    description=spec.get("description", instance.get("desc", "")))
        services = {key: {"name": value["name"], "price": value["price"], "kind": value["kind"]}
                    for key, value in row.get("services", {}).items() if _available(data, character, value, override)}
        selling = {}
        for ident, item, _ in _sellable(actor):
            spec, template, _ = _product(data, {"instance": item})
            if (not row.get("categories") or spec["category"] in row["categories"]) and (
                    template or spec["category"] in row.get("native_prices", {})):
                selling[ident] = dict(name=item["name"], qty=item.get("qty", 1))
        result.append(dict(id=key, name=row["name"], description=row.get("description", ""),
                           location=row.get("location", ""), stock=lines, services=services, selling=selling,
                           wallet=coins(_purse(actor))))
    return result


def _trade_quote(data, identity, character, merchant_id, operation, subject, quantity, override):
    _outside(data)
    merchant = _shop(data, identity, character, merchant_id, override)
    a._integer(quantity, "Количество", 1, MAX_MONEY)
    actor = items._sheet(data, character)
    if operation == "buy":
        row = merchant["stock"].get(subject)
        if not row or not _available(data, character, row, override) or (row["qty"] is not None and quantity > row["qty"]):
            raise ValueError("Товар недоступен или его недостаточно")
        if "instance" in row and quantity != row["qty"]:
            raise ValueError("Существующий экземпляр или стопка передаётся целиком")
        if "template" in row and quantity > 100:
            raise ValueError("За один раз можно купить до 100 единиц шаблона")
        spec, _, instance = _product(data, row)
        if items._hero(actor) and spec.get("slot"):
            items.hero_slot(actor, spec["slot"])
            items._hero_stats(spec["bonuses"])
        result = _price(data, character, merchant, row, quantity=quantity)
        name = instance.get("name", spec["name"])
    elif operation == "sell":
        entry = next(((item, collection) for ident, item, collection in _sellable(actor) if ident == subject), None)
        if entry is None or quantity != entry[0].get("qty", 1):
            raise ValueError("Товар для продажи отсутствует или требуется целая стопка")
        item, collection = entry
        spec, _, _ = _product(data, {"instance": item})
        if not override and merchant.get("categories") and spec["category"] not in merchant["categories"]:
            raise ValueError("Торговец не выкупает эту категорию")
        result = _price(data, character, merchant, {"instance": item}, selling=True, quantity=quantity)
        name = item["name"]
        row = (item, collection)
    elif operation == "service":
        row = merchant.get("services", {}).get(subject)
        if not row or quantity != 1 or not _available(data, character, row, override):
            raise ValueError("Услуга недоступна")
        result = dict(base=row["price"], factors=[], total=row["price"], fixed=True)
        name = row["name"]
    else:
        raise ValueError("Неизвестная операция")
    wallet = coins(_purse(actor))
    if operation == "sell":
        reason = "У торговца недостаточно валюты" if merchant.get("cash") is not None and merchant["cash"] < result["total"] else ""
        if wallet+result["total"] > MAX_MONEY:
            reason = "Переполнен кошелёк персонажа"
    else:
        reason = "Недостаточно средств" if wallet < result["total"] else ""
        if merchant.get("cash") is not None and merchant["cash"]+result["total"] > MAX_MONEY:
            reason = "Переполнен кошелёк торговца"
        if operation == "service" and row["kind"] == "mana" and "mana_max" not in actor:
            reason = "У персонажа нет маны"
        if operation == "service" and row["kind"] == "resource":
            from kalista_ability_runtime import _balance

            if _balance(data, actor, row["resource"]) is None:
                reason = "Персонажу недоступен этот ресурс"
    return dict(**result, name=name, wallet=wallet, quantity=quantity, reason=reason), actor, merchant, row


def quote(data, identity, character, merchant, operation, subject, quantity=1, *, override=False):
    result, _, _, _ = _trade_quote(data, identity, character, merchant, operation, subject, quantity, override)
    return result


def _receive(actor, item, owner):
    item = deepcopy(item)
    if items.INSTANCE in item:
        if "growth" in item and item["growth"]["owner"] != owner:
            from kalista_growth import rebind

            rebind(item, owner, items._level(actor))
        items._add_instance(actor, item, owner)
    else:
        items._rows(actor, "inventory").append(item)


def _remove_source_effects(data, token, item):
    from kalista_ability_runtime import TIMED, _remove, _timed_actors

    if items.INSTANCE not in item:
        return
    source = ("item:" if "slot" in item else "consume:") + item["id"]
    for target, actor in _timed_actors(data):
        for row in list(actor.get(TIMED, ())):
            if row["owner"] == token and row.get("item_source") == source:
                _remove(data, target, row)


def _perform_service(data, character, token, service):
    from kalista_ability_runtime import atomic, gm_heal, gm_mana, _resource

    kind = service["kind"]
    if kind == "heal":
        gm_heal(data, token, service.get("amount", 0))
    elif kind == "mana":
        actor = items._sheet(data, character)
        if "mana_max" not in actor:
            raise ValueError("У персонажа нет маны")
        gm_mana(data, token, service.get("amount", 0))
    elif kind == "resource":
        atomic(_resource)(data, token, service["resource"], service.get("amount", 0), clamp=True)
    elif kind == "rest":
        if character == HERO_ID:
            e.rest_kalista(data)
        else:
            from kalista_player_model import edit_player_sheet, sheet_snapshot

            candidate = edit_player_sheet(data, "rest", None, sheet_snapshot(data, "rest", character_id=character),
                                          character_id=character)
            data.update(candidate)


def transact(data, identity, character, merchant_id, operation, subject, quantity, *, expected_total, request,
             override=False):
    a._id(request, "ID операции")
    a._integer(expected_total, "Подтверждаемая цена")
    token = _token(data, identity, character)
    if any(row.get("request") == request for row in component(data)["history"]):
        raise ValueError("Эта сделка уже обработана")
    candidate = deepcopy(data)
    price, actor, merchant, row = _trade_quote(candidate, identity, character, merchant_id, operation, subject, quantity, override)
    total = price["total"]
    if total != expected_total:
        raise ValueError("Цена изменилась. Подтвердите новую сумму")
    if price["reason"]:
        raise ValueError(price["reason"])
    cash = merchant.get("cash")
    _set_coins(actor, price["wallet"] + (total if operation == "sell" else -total))
    if cash is not None:
        a._integer(cash + (-total if operation == "sell" else total), "Кошелёк торговца")
        merchant["cash"] = cash + (-total if operation == "sell" else total)
    status = "completed"
    if operation == "buy":
        owner = equipment_owner(candidate, token)
        if "instance" in row:
            _receive(actor, row["instance"], owner)
            del merchant["stock"][subject]
        else:
            spec = items._catalog(candidate)["templates"][row["template"]]
            for _ in range(1 if spec["stackable"] else quantity):
                _receive(actor, items._make_instance(candidate, row["template"], quantity if spec["stackable"] else 1), owner)
            if row["qty"] is not None:
                row["qty"] -= quantity
    elif operation == "sell":
        item, collection = row
        _remove_source_effects(candidate, token, item)
        collection.remove(item)
        item.setdefault("id", uuid4().hex)
        merchant["stock"][uuid4().hex] = dict(instance=item, qty=quantity, keep=True)
    elif row.get("approval") or row["kind"] not in {"heal", "mana", "resource", "rest"}:
        status = "pending"
    else:
        _perform_service(candidate, character, token, row)
    terms = {"terms": {field: row[field] for field in ("kind", "amount", "resource") if field in row}} if operation == "service" else {}
    _log(candidate, operation, reason=price["name"], character=character, merchant=merchant_id,
         request=request, subject=subject, total=total, quantity=quantity, status=status, **terms)
    _message(candidate, "Торговая операция")
    items._publish(data, candidate)


def _message(data, text):
    data["combat_log"].insert(0, text)
    del data["combat_log"][80:]


def approve(data, identity, request, *, reason):
    a._gm(identity)
    _outside(data)
    a._text(reason, "Причина подтверждения", required=True)
    candidate = deepcopy(data)
    row = next((row for row in component(candidate)["history"] if row.get("request") == request), None)
    if not row or row["kind"] != "service" or row["status"] != "pending":
        raise ValueError("Нет услуги, ожидающей подтверждения")
    service = row["terms"]
    token = _token(candidate, identity, row["character"])
    row["status"] = "completed"
    _perform_service(candidate, row["character"], token, service)
    _log(candidate, "approval", reason=reason, merchant=row["merchant"], character=row["character"], subject=request)
    items._publish(data, candidate)


def _restock(data, ident, clock):
    state = component(data)
    merchant = state["merchants"][ident]
    rules = merchant.get("restock")
    if not rules:
        raise ValueError("У торговца нет правил пополнения")
    keep = {key: row for key, row in merchant["stock"].items()
            if "instance" in row or row.get("keep", not row.get("generated"))}
    used = {line.get("template") for line in keep.values()}
    pool = [(key, row) for key, row in items._catalog(data)["templates"].items()
            if key not in used and (not rules.get("categories") or row["category"] in rules["categories"])
            and (not rules.get("rarities") or row["rarity"] in rules["rarities"])
            and rules.get("min_level", 1) <= row["min_level"] <= rules.get("max_level", a.MAX_LEVEL)]
    sequence = merchant.get("restocks", 0)+1
    Random(f"{ident}:{clock}:{sequence}").shuffle(pool)
    left = rules.get("budget")
    count = rules["count"]
    for key, row in pool:
        if not count:
            break
        cost = row["price"]*COINS["gold"]
        if left is not None:
            if cost > left:
                continue
            left -= cost
        keep[uuid4().hex] = dict(template=key, qty=1, generated=True)
        count -= 1
    merchant.update(stock=keep, last=clock, restocks=sequence)


def restock(data, identity, merchant):
    a._gm(identity)
    _outside(data)
    a._reference(merchant, component(data)["merchants"], "Торговец")
    _restock(data, merchant, component(data)["clock"])


def advance_period(data, identity, amount):
    a._gm(identity)
    _outside(data)
    a._integer(amount, "Число игровых периодов", 1)
    candidate = deepcopy(data)
    state = _edit(candidate)
    state["clock"] += amount
    for ident, row in state["merchants"].items():
        period = row.get("restock", {}).get("period", 0)
        if period and state["clock"] - row.get("last", 0) >= period:
            _restock(candidate, ident, state["clock"])
    items._publish(data, candidate)


def scenario_links(data, event, ref, to=None):
    return [(key, row) for key, row in component(data)["links"].items()
            if row["event"] == event and row["ref"] == ref and row.get("to") == to]


def scenario_allowed(data, event, ref, to=None, character=None):
    return all(allows(data, character if character is not None else row.get("character"), row.get("gate"))
               for _, row in scenario_links(data, event, ref, to))


def scenario_rewards(data, identity, event, ref, to=None):
    for ident, row in scenario_links(data, event, ref, to):
        if row.get("rewards") and ident not in component(data)["claims"]:
            for reward in row["rewards"]:
                adjust_reputation(data, identity, reward["target"], reward["change"], character=reward.get("character"),
                                  reason=f"Сценарная награда · {ref}")
            _edit(data)["claims"].append(ident)


def public_reputation(data, identity, character):
    _token(data, identity, character)
    state = component(data)
    tiers = state["settings"].get("tiers", [])
    targets = _targets(data)
    rows = []
    scopes = ((False, state["reputation"].get(character, {})), (True, state["party"]))
    for party, scores in scopes:
        for target, value in scores.items():
            kind, _, key = target.partition(":")
            if kind in {"region", "faction"} and not state[kind+"s"].get(key, {}).get("public", True):
                continue
            if kind == "npc" and "scenario_progress" in data:
                visited = data["scenario_progress"]["visited"]
                if not any(key in data["scenario"]["scenes"][scene]["npc_ids"] for scene in visited):
                    continue
            name = next((tier["name"] for tier in reversed(tiers) if value >= tier["threshold"]), "")
            rows.append(dict(target=targets[target], score=value, tier=name, party=party))
    factions = [dict(name=row["name"], description=row.get("description", ""),
                     type=row.get("type", ""), territory=row.get("territory", ""),
                     rank=ranks.get(key), benefits=row.get("benefits", "") if key in ranks else "",
                     restrictions=row.get("restrictions", "") if key in ranks else "")
                for key, row in state["factions"].items() if row.get("public", True)
                for ranks in [state["memberships"].get(character, {})]]
    return rows, factions


def write_operation(path, identity, expected_revision, operation, *args, **kwargs):
    if operation not in (configure, adjust_currency, adjust_reputation, membership, transact, approve, restock, advance_period):
        raise ValueError("Неизвестная операция экономики")
    if operation is not transact:
        a._gm(identity)
    data, current = read_state(path)
    if current != expected_revision:
        raise StaleState("Кампания изменилась. Обновите предложение")
    candidate = e.migrate_save(e.DEFAULT if data is None else data)
    result = operation(candidate, identity, *args, **kwargs)
    return result, write_state(path, candidate, current, e.migrate_save)
