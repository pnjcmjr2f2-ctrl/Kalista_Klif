"""Streamlit administration and the authorised shop view."""
from copy import deepcopy
from uuid import uuid4

import streamlit as st

import kalista_ability_ui as ui
import kalista_economy as eco
import kalista_items as items
from kalista_characters import list_characters
from kalista_item_ui import _text
from kalista_rarity import RARITIES

ALL = {"": "Не задано"}
CURRENCY = "мед."
COST_FIELDS = {"rarity": "Редкость", "level": "Уровень", "improvement": "Улучшение"}


def _choices(values):
    return {value: value for value in values}


def _input(label, key, value, minimum=None, maximum=None):
    kwargs = {}
    if minimum is not None:
        kwargs["min_value"] = minimum
    if maximum is not None:
        kwargs["max_value"] = maximum
    return ui._input(st.number_input, label, value=value, key=key, **kwargs)


def _flag(label, key, value=False):
    return ui._input(st.checkbox, label, value=value, key=key)


def _optional(label, options, key, value=""):
    return ui._pick(label, {**ALL, **options}, key, value or "")


def _gate(data, key, old, label="Ограничить по репутации"):
    if not _flag(label, key+"enabled", bool(old)):
        return None
    targets = eco._targets(data)
    if not targets:
        st.info("Добавьте регион, фракцию или NPC.")
        return None
    old = old or {}
    target = ui._pick("Цель репутации", targets, key+"target", old.get("target"))
    party = _flag("Учитывать репутацию всего отряда", key+"party", old.get("party", False))
    minimum = _input("Минимум репутации", key+"min", old.get("min", 0))
    result = dict(target=target, party=party, min=minimum)
    if _flag("Задать верхний порог", key+"max?", "max" in old):
        result["max"] = _input("Максимум репутации", key+"max", old.get("max", 100))
    return result


def _pricing(data, key, old):
    value = {"all": _input("Общий коэффициент", key+"all", float(old.get("all", 1)), 0., 100.),
             "level": _input("Прибавка коэффициента за уровень", key+"level", float(old.get("level", 0)), 0., 100.),
             "improvement": _input("Прибавка за степень улучшения", key+"upgrade", float(old.get("improvement", 0)), 0., 100.)}
    for field, label, labels in (
            ("categories", "Категории с поправкой", _choices(sorted(items.CATEGORIES))),
            ("rarities", "Редкости с поправкой", _choices(RARITIES)),
            ("items", "Шаблоны с поправкой", ui._names(items._catalog(data)["templates"]))):
        keys = ui._many(label, labels, key+field, old.get(field, {}))
        value[field] = {ident: _input("Коэффициент · "+labels[ident], key+field+ident,
                                      float(old.get(field, {}).get(ident, 1)), 0., 100.) for ident in keys}
    return value


def _save(write, key, revision, label, collection, record, ident=None, *, disabled=False, result=None, **kwargs):
    seen = ui._form_revision(key, revision)
    if ui._button(label, key=key+"save", disabled=disabled or seen != revision):
        ui._commit(write, key, seen, eco.configure, collection, record, ident=ident, result=result, **kwargs)


def render_trade(data, identity, character, revision, write, key, *, override=False):
    st.subheader("Торговля")
    records = {row["id"]: row for row in eco.shop_view(data, identity, character, override=override)}
    if not records:
        st.info("Нет доступных торговцев")
        return
    selected = ui._pick("Торговец", ui._names(records), key+"merchant")
    merchant = records[selected]
    if merchant["description"] or merchant["location"]:
        st.write(" · ".join(filter(None, [merchant["description"], merchant["location"]])))
    st.caption(f"Кошелёк · {merchant['wallet']} {CURRENCY}")
    operations = {"buy": ("Купить", "stock"), "sell": ("Продать", "selling"), "service": ("Услуга", "services")}
    operation = ui._pick("Операция торговли", {k: label for k, (label, _) in operations.items()}, key+"operation")
    rows = merchant[operations[operation][1]]
    if not rows:
        st.info("Нет доступных предложений")
        return
    offer = ui._pick("Предложение", ui._names(rows), key+selected+operation+"offer")
    row = rows[offer]
    if row.get("description"):
        st.write(row["description"])
    if operation == "buy":
        st.caption(f"{row['rarity']} · Уровень использования от {row['min_level']}")
        st.caption("Запас · " + (str(row["qty"]) if row["qty"] is not None else "без ограничения"))
    form = f"{key}{selected}:{operation}:{offer}:{revision}:"
    if operation == "buy" and not row["exact"]:
        qty = st.number_input("Количество", 1, min(row["qty"] or 100, 100), 1, key=form+"qty")
    else:
        qty = row.get("qty", 1)
    try:
        price = eco.quote(data, identity, character, selected, operation, offer, qty, override=override)
    except ValueError as exc:
        st.info(str(exc))
        return
    st.write(f"{price['name']} × {qty} · {price['total']} {CURRENCY}")
    st.caption("Цена фиксирована" if price["fixed"] else f"База за единицу · {price['base']} {CURRENCY}")
    for label, factor in price["factors"]:
        st.caption(f"{label} × {factor:g}")
    if price["reason"]:
        st.warning(price["reason"])
    if st.button("Подтвердить сделку", key=form+"execute", disabled=bool(price["reason"])):
        try:
            write(revision, eco.transact, character, selected, operation, offer, qty,
                  expected_total=price["total"], request=uuid4().hex, override=override)
        except (ValueError, OSError) as exc:
            st.error(str(exc))
        else:
            st.session_state["_economy_notice"] = "Сделка записана"
            st.rerun()
    if (notice := st.session_state.pop("_economy_notice", None)):
        st.success(notice)


def render_reputation(data, identity, character):
    rows, factions = eco.public_reputation(data, identity, character)
    st.subheader("Репутация")
    for row in rows:
        name = row["target"] + (" · отряд" if row["party"] else "")
        st.write(f"{name} · {row['score']} {row['tier']}")
    for row in factions:
        with st.expander(row["name"]):
            st.write(row["description"])
            st.caption(" · ".join(filter(None, [row["type"], row["territory"]])))
            if row["rank"] is not None:
                st.caption("Звание · " + (row["rank"] or "Участник"))
            for key in ("benefits", "restrictions"):
                if row[key]:
                    st.write(row[key])


def _stock(data, merchant, ident, revision, write, key):
    rows = merchant["stock"]
    records = {key: eco._product(data, row)[2].get("name", eco._product(data, row)[0]["name"]) for key, row in rows.items()}
    selected = ui._pick("Позиция ассортимента", {"": "Новый товар", **ui._labels(records)}, key+"line")
    key += selected+":"
    old = rows.get(selected, {})
    templates = ui._names(items._catalog(data)["templates"])
    if "instance" in old:
        line = deepcopy(old)
        st.caption(old["instance"]["name"])
    else:
        if not templates:
            st.info("Создайте шаблон предмета или установите его из библиотеки.")
            return
        template = ui._pick("Товар из каталога", templates, key+"template", old.get("template"))
        unlimited = _flag("Неограниченный запас", key+"unlimited", bool(old) and old["qty"] is None)
        quantity = None if unlimited else _input("Запас товара", key+"qty", old.get("qty") if old.get("qty") is not None else 1, 0)
        line = dict(template=template, qty=quantity)
        if old.get("generated"):
            line["generated"] = True
        if not old and _flag("Создать отдельный экземпляр", key+"exact"):
            instance = items._make_instance(data, template, 1)
            line = dict(instance=instance, qty=1)
    if _flag("Фиксированная цена в меди", key+"fixed?", "fixed" in old):
        line["fixed"] = _input("Цена за единицу в меди", key+"fixed", old.get("fixed", 0), 0)
    else:
        line.pop("fixed", None)
    line["included"] = ui._many("Уже учтено в базовой цене", COST_FIELDS, key+"included", old.get("included", []))
    line["keep"] = _flag("Сохранять при пополнении", key+"keep", old.get("keep", not old.get("generated")))
    line["hidden"] = _flag("Скрывать до допуска ведущего или выполнения условия", key+"hidden", old.get("hidden", False))
    gate = _gate(data, key+"gate:", old.get("gate"))
    if gate:
        line["gate"] = gate
    else:
        line.pop("gate", None)
    candidate = deepcopy(merchant)
    candidate["stock"][selected or uuid4().hex] = line
    _save(write, key, revision, "Сохранить товар", "merchants", candidate, ident, disabled=data["combat_active"])


def _services(data, merchant, ident, revision, write, key):
    rows = merchant.get("services", {})
    selected = ui._pick("Платная услуга", {"": "Новая услуга", **ui._names(rows)}, key+"choice")
    key += selected+":"
    old = rows.get(selected, {})
    name = _text("Название услуги", key+"name", old.get("name", ""))
    kind = ui._pick("Вид услуги", eco.SERVICES, key+"kind", old.get("kind", "other"))
    record = dict(name=name, kind=kind, price=_input("Цена услуги в меди", key+"price", old.get("price", 0), 0))
    if kind in {"heal", "mana", "resource"}:
        record["amount"] = _input("Объём восстановления", key+"amount", old.get("amount", 1), 1)
    if kind == "resource":
        records = ui._names(items._abilities(data)["resources"])
        if not records:
            st.info("Сначала определите уникальный ресурс кампании.")
            return
        record["resource"] = ui._pick("Восстанавливаемый ресурс", records, key+"resource", old.get("resource"))
    record["approval"] = _flag("Выполнить после подтверждения ведущего", key+"approval", old.get("approval", False))
    if rule := _gate(data, key+"gate:", old.get("gate")):
        record["gate"] = rule
    candidate = deepcopy(merchant)
    candidate.setdefault("services", {})[selected or uuid4().hex] = record
    _save(write, key, revision, "Сохранить услугу", "merchants", candidate, ident, disabled=data["combat_active"])


def _restock_fields(key, old):
    if not _flag("Настроить пополнение", key+"enabled", bool(old)):
        return None
    row = dict(count=_input("Новых позиций", key+"count", old.get("count", 1), 0, 50),
               period=_input("Период обновления (0 — вручную)", key+"period", old.get("period", 0), 0),
               categories=ui._many("Категории пополнения", _choices(sorted(items.CATEGORIES)), key+"cats", old.get("categories", [])),
               rarities=ui._many("Редкости пополнения", _choices(RARITIES), key+"rarity", old.get("rarities", [])),
               min_level=_input("Минимальный уровень товара", key+"low", old.get("min_level", 1), 1, 1650),
               max_level=_input("Максимальный уровень товара", key+"high", old.get("max_level", 1650), 1, 1650))
    if _flag("Ограничить бюджет пополнения", key+"budget?", "budget" in old):
        row["budget"] = _input("Бюджет в меди", key+"budget", old.get("budget", 0), 0)
    return row


def _merchant(data, revision, write, root):
    state = eco.component(data)
    redirect = st.session_state.pop(root+"show", None)
    if redirect:
        st.session_state.pop(root+"pick", None)
        ui._values()[root+"pick"] = redirect
    ident = ui._pick("Торговец для настройки", {"": "Новый торговец", **ui._names(state["merchants"])}, root+"pick")
    key = root+ident+":"
    old = state["merchants"].get(ident, {})
    record = {**deepcopy(old), "stock": deepcopy(old.get("stock", {}))}
    record["name"] = _text("Название торговца", key+"name", old.get("name", ""))
    for field, label in (("description", "Описание торговца"), ("location", "Местоположение"), ("specialization", "Специализация")):
        record[field] = _text(label, key+field, old.get(field, ""))
    if _flag("Ограничить кошелёк торговца", key+"cash?", old.get("cash") is not None):
        record["cash"] = _input("Запас валюты торговца в меди", key+"cash", old.get("cash") or 0, 0)
    else:
        record["cash"] = None
    with st.expander("Регион, условия и коэффициенты"):
        for field, label, choices in (("region", "Регион торговца", ui._names(state["regions"])),
                                       ("faction", "Фракция торговца", ui._names(state["factions"])),
                                       ("npc", "NPC торговца", {row["id"]: row["name"] for row in data["npcs"]}),
                                       ("scene", "Только в сцене", {row["id"]: row["name"] for row in data["scenes"]})):
            if value := _optional(label, choices, key+field, old.get(field, "")):
                record[field] = value
            else:
                record.pop(field, None)
        record["public"] = _flag("Показывать игрокам", key+"public", old.get("public", True))
        for field, label in (("markup", "Наценка"), ("buyback", "Коэффициент выкупа"), ("discount", "Коэффициент скидки")):
            record[field] = _input(label, key+field, float(old.get(field, 1)), 0., 100.)
        if rule := _gate(data, key+"gate:", old.get("gate"), "Ограничить обслуживание по репутации"):
            record["gate"] = rule
        else:
            record.pop("gate", None)
        choices = _choices(sorted(items.CATEGORIES))
        record["categories"] = ui._many("Покупаемые у игроков категории (пусто — все)", choices,
                                       key+"categories", old.get("categories", []))
        legacy = ui._many("Категории обычного инвентаря с назначенной ценой", choices, key+"legacy", old.get("native_prices", {}))
        record["native_prices"] = {name: _input("База в меди · "+name, key+"legacy:"+name,
                                               old.get("native_prices", {}).get(name, 0), 0) for name in legacy}
    with st.expander("Репутационные поправки к цене"):
        previous = old.get("adjustments", [])
        count = _input("Количество поправок", key+"adjustments", len(previous), 0, 20)
        adjustments = []
        for index in range(count):
            row = previous[index] if index < len(previous) else {}
            prefix = f"{key}adjustment:{index}:"
            st.caption(f"Поправка {index+1}")
            rule = _gate(data, prefix, row.get("gate"), "Включить условную цену")
            if rule:
                adjustments.append(dict(gate=rule, factor=_input("Коэффициент цены", prefix+"factor",
                                                                float(row.get("factor", 1)), 0., 100.)))
        record["adjustments"] = adjustments
    with st.expander("Пополнение ассортимента"):
        if rules := _restock_fields(key+"restock:", old.get("restock", {})):
            record["restock"] = rules
        else:
            record.pop("restock", None)
        if ident and "restock" in old and ui._button("Пополнить сейчас", key=key+"refill", disabled=data["combat_active"]):
            ui._commit(write, key, revision, eco.restock, ident)
    extras = {}
    if old.get("cash") != record.get("cash"):
        extras["reason"] = _text("Причина изменения кошелька торговца", key+"cash-reason", "Настройка торговца")
    _save(write, key, revision, "Сохранить торговца", "merchants", record, ident or None,
          disabled=data["combat_active"], result=root+"show", **extras)
    if ident:
        with st.expander("Ассортимент"):
            _stock(data, old, ident, revision, write, key+"stock:")
        with st.expander("Услуги"):
            _services(data, old, ident, revision, write, key+"service:")


def _regions(data, revision, write, root):
    records = eco.component(data)["regions"]
    ident = ui._pick("Регион", {"": "Новый регион", **ui._names(records)}, root+"pick")
    key = root+ident+":"
    old = records.get(ident, {})
    row = dict(name=_text("Название региона", key+"name", old.get("name", "")),
               description=_text("Описание региона", key+"desc", old.get("description", ""), multiline=True),
               public=_flag("Название открыто игрокам", key+"public", old.get("public", True)))
    with st.expander("Региональные поправки"):
        row["pricing"] = _pricing(data, key+"pricing:", old.get("pricing", {}))
    _save(write, key, revision, "Сохранить регион", "regions", row, ident or None, disabled=data["combat_active"])


def _settings(data, revision, write, key):
    old = eco.component(data)["settings"]
    row = dict(minimum=_input("Минимум шкалы репутации", key+"min", old.get("minimum", -100)),
               maximum=_input("Максимум шкалы репутации", key+"max", old.get("maximum", 100)))
    with st.expander("Общие коэффициенты цены"):
        row["pricing"] = _pricing(data, key+"pricing:", old.get("pricing", {}))
        names = ui._names(items._catalog(data)["templates"])
        selected = ui._many("Шаблоны с коэффициентами в базовой цене", names, key+"basis", old.get("price_basis", {}))
        row["price_basis"] = {ident: ui._many("Уже учтено · "+names[ident], COST_FIELDS, key+"basis:"+ident,
                              old.get("price_basis", {}).get(ident, [])) for ident in selected}
    with st.expander("Уровни отношений"):
        previous = old.get("tiers", [])
        count = _input("Число уровней отношений", key+"count", len(previous), 0, 20)
        tiers = []
        for index in range(count):
            default = eco.DEFAULT_TIERS[index] if index < len(eco.DEFAULT_TIERS) else (81+index, "")
            record = previous[index] if index < len(previous) else dict(zip(("threshold", "name"), default))
            tiers.append(dict(threshold=_input(f"Порог {index+1}", key+str(index)+"threshold", record["threshold"]),
                              name=_text(f"Отношение {index+1}", key+str(index)+"name", record["name"])))
        row["tiers"] = tiers
    _save(write, key, revision, "Сохранить правила экономики", "settings", row, disabled=data["combat_active"])


def _faction(data, revision, write, root):
    records = eco.component(data)["factions"]
    names = ui._names(records)
    ident = ui._pick("Фракция", {"": "Новая фракция", **names}, root+"pick")
    key = root+ident+":"
    old = records.get(ident, {})
    row = dict(name=_text("Название фракции", key+"name", old.get("name", "")),
               public=_flag("Открытая фракция", key+"public", old.get("public", True)))
    for field, label in (("description", "Описание фракции"), ("type", "Тип организации"), ("territory", "Территория"),
                         ("benefits", "Преимущества членов"), ("restrictions", "Ограничения членов")):
        row[field] = _text(label, key+field, old.get(field, ""))
    npc = {record["id"]: record["name"] for record in data["npcs"]}
    row["npcs"] = ui._many("Связанные NPC", npc, key+"npc", old.get("npcs", []))
    ranks = _text("Звания через запятую", key+"ranks", ", ".join(old.get("ranks", [])))
    row["ranks"] = list(dict.fromkeys(value.strip() for value in ranks.split(",") if value.strip()))
    with st.expander("Членство и отношения"):
        if gate := _gate(data, key+"gate:", old.get("gate"), "Ограничить вступление по репутации"):
            row["gate"] = gate
        other = {key: value for key, value in names.items() if key != ident}
        relations = ui._many("Фракции с особыми отношениями", other, key+"other", old.get("relations", {}))
        row["relations"] = {ref: _text("Отношение к «"+names[ref]+"»", key+ref, old.get("relations", {}).get(ref, ""))
                            for ref in relations}
    _save(write, key, revision, "Сохранить фракцию", "factions", row, ident or None, disabled=data["combat_active"])


def _members(data, revision, write, root, actors):
    chars = ui._labels({row.character_id: row.name for row in actors})
    if not chars:
        return
    targets = eco._targets(data)
    if targets:
        with st.expander("Изменить репутацию", expanded=True):
            key = root+"adjust:"
            who = ui._pick("Получатель репутации", {"": "Весь отряд", **chars}, key+"who")
            target = ui._pick("К кому меняется отношение", targets, key+"target")
            current = eco.reputation(data, who or None, target, party=not who)
            st.caption(f"Текущее значение · {current}")
            absolute = _flag("Установить точное значение", key+"absolute")
            value = _input("Значение репутации", key+"score", current if absolute else 0)
            reason = _text("Причина изменения репутации", key+"why")
            seen = ui._form_revision(key, revision)
            if ui._button("Записать репутацию", key=key+"save", disabled=seen != revision):
                ui._commit(write, key, seen, eco.adjust_reputation, target, value, character=who or None,
                           absolute=absolute, reason=reason)
    factions = eco.component(data)["factions"]
    if factions:
        with st.expander("Членство и звания"):
            key = root+"membership:"
            character = ui._pick("Персонаж фракции", chars, key+"char")
            faction = ui._pick("Организация", ui._names(factions), key+"org")
            prefix = key+character+faction+":"
            old = eco.component(data)["memberships"].get(character, {}).get(faction)
            options = {None: "Вне фракции", "": "Участник без звания", **_choices(factions[faction].get("ranks", []))}
            rank = ui._pick("Звание", options, prefix+"rank", old)
            reason = _text("Причина изменения членства", prefix+"why")
            override = _flag("Разрешить вступление вручную", prefix+"override")
            seen = ui._form_revision(prefix, revision)
            if ui._button("Сохранить членство", key=prefix+"save", disabled=seen != revision):
                ui._commit(write, prefix, seen, eco.membership, character, faction, rank, reason=reason, override=override)


def _links(data, revision, write, root, actors):
    definition = data.get("scenario")
    if not definition:
        st.info("Репутационные события настраиваются после установки сценария.")
        return
    existing = eco.component(data)["links"]
    ident = ui._pick("Настроенное событие", {"": "Новая связь", **{
        key: f"{row['event']} · {row['ref']}" for key, row in existing.items()}}, root+"pick")
    old = existing.get(ident, {})
    key = root+ident+":"
    event = ui._pick("Тип события", {"quest": "Квест", "scene": "Завершение сцены", "transition": "Переход"},
                     key+"kind", old.get("event", "quest"))
    records = definition["quests" if event == "quest" else "scenes"]
    if event == "transition":
        records = {key: row for key, row in records.items() if row["transitions"]}
    if not records:
        st.caption("Нет подходящих событий.")
        return
    ref = ui._pick("Сценарное событие", ui._names(records), key+event+"event", old.get("ref"))
    row = dict(event=event, ref=ref)
    if event == "transition":
        choices = {rule["to"]: definition["scenes"][rule["to"]]["name"] for rule in records[ref]["transitions"]}
        row["to"] = ui._pick("Цель перехода", choices, key+ref+"to", old.get("to"))
    chars = ui._labels({row.character_id: row.name for row in actors})
    if event != "scene" and (gate := _gate(data, key+"gate:", old.get("gate"))):
        row["gate"] = gate
        if target := _optional("Персонаж условия", chars, key+"tester", old.get("character", "")):
            row["character"] = target
    if eco._targets(data):
        previous = old.get("rewards", [])
        count = _input("Число изменений репутации", key+"rewards", len(previous), 0, 20)
        row["rewards"] = []
        for index in range(count):
            base = previous[index] if index < len(previous) else {}
            prefix = key+str(index)+":"
            target = ui._pick("Цель награды", eco._targets(data), prefix+"target", base.get("target"))
            score = _input("Изменение за событие", prefix+"amount", base.get("change", 0))
            entry = dict(target=target, change=score)
            if actor := ui._pick("Получатель награды", {"": "Весь отряд", **chars}, prefix+"who", base.get("character", "")):
                entry["character"] = actor
            row["rewards"].append(entry)
    _save(write, key, revision, "Сохранить сценарную связь", "links", row, ident or None, disabled=data["combat_active"])


def render_gm(page, data, identity, campaign, revision, write):
    from kalista_abilities import _gm

    _gm(identity)
    root = f"{ui.EDIT_PREFIX}economy:{campaign}:{page}:"
    actors = list_characters(data)
    tradable = ui._labels({row.character_id: row.name for row in actors if row.character_id == eco.HERO_ID
                          or data["characters"][row.character_id].get("sheet_profile")})
    st.header(page)
    if page == "Торговля":
        section = ui._pick("Раздел торговли", {"merchant": "Торговцы", "trade": "Предложения", "approval": "Подтверждение услуг"}, root+"section")
        if section == "merchant":
            _merchant(data, revision, write, root+"merchant:")
        elif section == "trade" and tradable:
            character = ui._pick("Участник сделки", tradable, root+"character")
            override = _flag("Разрешить сделку вручную", root+"override")
            render_trade(data, identity, character, revision, write, root+character+":", override=override)
        elif section == "approval":
            records = eco.component(data)["history"]
            pending = {row["request"]: f"{row['reason']} · {row['character']}" for row in records
                       if row["kind"] == "service" and row["status"] == "pending"}
            if not pending:
                st.info("Нет услуг на подтверждение.")
            else:
                request = ui._pick("Ожидающая услуга", pending, root+"request")
                key = root+request+":"
                reason = _text("Причина подтверждения", key+"reason", "Услуга выполнена")
                if ui._button("Подтвердить выполнение услуги", key=key+"approve", disabled=data["combat_active"]):
                    ui._commit(write, key, revision, eco.approve, request, reason=reason)
    elif page == "Экономика":
        section = ui._pick("Раздел экономики", {"rules": "Правила", "regions": "Регионы", "ledger": "Журнал и валюта"}, root+"section")
        if section == "rules":
            _settings(data, revision, write, root+"rules:")
        elif section == "regions":
            _regions(data, revision, write, root+"regions:")
        else:
            state = eco.component(data)
            st.write(f"Игровой период · {state['clock']}")
            with st.expander("Продвинуть игровое время"):
                count = _input("Периодов вперёд", root+"clock", 1, 1)
                if ui._button("Продвинуть период", key=root+"advance", disabled=data["combat_active"]):
                    ui._commit(write, root, revision, eco.advance_period, count)
            if tradable:
                with st.expander("Административная правка валюты"):
                    character = ui._pick("Персонаж для изменения валюты", tradable, root+"character")
                    key = root+character+":"
                    amount = _input("Сумма в меди", key+"amount", 0)
                    absolute = _flag("Установить остаток", key+"absolute")
                    reason = _text("Причина изменения валюты", key+"reason")
                    seen = ui._form_revision(key, revision)
                    if ui._button("Записать изменение валюты", key=key+"save", disabled=seen != revision):
                        ui._commit(write, key, seen, eco.adjust_currency, character, amount, reason=reason, absolute=absolute)
            if state["history"]:
                st.json(state["history"][-100:][::-1], expanded=False)
    else:
        section = ui._pick("Раздел фракций", {"factions": "Фракции", "members": "Репутация и членство",
                            "links": "Сценарные связи", "history": "История"}, root+"section")
        if section == "factions":
            _faction(data, revision, write, root+"factions:")
        elif section == "members":
            _members(data, revision, write, root+"members:", actors)
        elif section == "links":
            _links(data, revision, write, root+"links:", actors)
        else:
            st.json([row for row in eco.component(data)["history"] if row["kind"] in {"membership", "reputation"}][-100:][::-1],
                    expanded=False)
