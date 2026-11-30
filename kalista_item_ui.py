"""Streamlit forms for campaign item templates, sets and reward tables."""
import streamlit as st

import kalista_abilities as a
import kalista_ability_ui as ui
import kalista_item_loot as loot
import kalista_items as items
from kalista_characters import HERO_ID, list_characters
from kalista_player_model import BONUSES, EQUIPMENT_SLOTS, STATS
from kalista_rarity import RARITIES

NEW = {"": "Создать"}


def _text(label, key, value="", *, multiline=False):
    return ui._input(st.text_area if multiline else st.text_input, label, value=value, key=key)


def _bonuses(prefix, old, scaling):
    keys = ui._many("Характеристики", {key: key for key in BONUSES}, prefix+"stats", old)
    values, rules = {}, {}
    for key in keys:
        base = old.get(key, 0)
        values[key] = ui._input(st.number_input, key, value=int(base) if key in STATS else float(base),
                                key=prefix+key)
        with st.expander(f"Рост · {key}"):
            rule = ui._scaling(prefix+key+":growth:", scaling.get(key))
            if rule:
                rules[key] = rule
    return values, rules


def _ability_catalog(data):
    component = data.get(a.COMPONENT, {})
    return component.get("abilities", {}), ui._names(component.get("resources", {}))


def _open_ability(campaign, ident):
    st.session_state["page"] = "Способности"
    if ident:
        st.session_state[f"{ui.EDIT_PREFIX}{campaign}:show-ability"] = ident


def _properties(data, record, *, level=None, states=None):
    definitions, resources = _ability_catalog(data)
    names = ui._names(definitions)
    if record.get("resources"):
        st.caption("Ресурсы экипировки · " + ", ".join(resources[key] for key in record["resources"]))
    for key in [*record.get("abilities", ()), *([record["use_ability"]] if record.get("use_ability") else [])]:
        definition = definitions[key]
        with st.expander(names[key]):
            st.caption("Определение способности кампании")
            if definition["description"]:
                st.write(definition["description"])
            current = (states or {}).get(key)
            ui._summary(definition, names, resources, level=level, overrides=current and current["overrides"])
            if current:
                ui._state_line(definition, current)
            else:
                st.caption(f"Перезарядка · {definition['cooldown']} / Заряды · {definition['charges']}")


def _templates(data, records, owners, root, revision, write, campaign):
    categories = {key: key for key in sorted(items.CATEGORIES)}
    query = _text("Поиск по названию", root+"search").casefold()
    category_filter = ui._pick("Фильтр категории", {None: "Все", **categories}, root+"filter")
    names = ui._names(records)
    filtered = {key: label for key, label in names.items()
                if query in records[key]["name"].casefold()
                and (not category_filter or records[key]["category"] == category_filter)}
    redirect = st.session_state.pop(root+"show", None)
    if redirect:
        st.session_state.pop(root+"pick", None)
        ui._values()[root+"pick"] = redirect
    ident = ui._pick("Шаблон предмета", {**NEW, **filtered}, root+"pick")
    old = records.get(ident, {})
    prefix = f"{root}template:{ident}:"
    seen = ui._form_revision(prefix, revision)
    locked = data["combat_active"] or seen != revision
    definitions, resources = _ability_catalog(data)
    ability_names = ui._names(definitions)
    name = _text("Название предмета", prefix+"name", old.get("name", ""))
    description = _text("Описание предмета", prefix+"desc", old.get("description", ""), multiline=True)
    category = ui._pick("Категория", categories, prefix+"category", old.get("category", "Оружие"))
    nonequip = category in {"Расходник", "Сюжетный предмет", "Реагент", "Свиток", "Книга", "Валюта"}
    slots = {} if category in {"Оружие", "Броня", "Украшение"} else {"": "Без экипировки"}
    if not nonequip:
        slots.update({key: key for key in EQUIPMENT_SLOTS})
    slot = ui._pick("Ячейка экипировки", slots, prefix+"slot:"+category, old.get("slot"))
    rarity = ui._pick("Редкость", {key: key for key in RARITIES}, prefix+"rarity", old.get("rarity"))
    price = ui._count("Стоимость", prefix+"price", old.get("price", 0), maximum=10**12)
    minimum = ui._count("Минимальный уровень", prefix+"level", old.get("min_level", 1), 1, a.MAX_LEVEL)
    bonuses, scaling, ability_ids, resource_ids = {}, {}, [], []
    use, charges, stack = None, 0, False
    if slot:
        bonuses, scaling = _bonuses(prefix, old.get("bonuses", {}), old.get("scaling", {}))
        ability_ids = ui._many("Особые свойства", ability_names, prefix+"abilities", old.get("abilities", []))
        resource_ids = ui._many("Ресурсы экипировки", resources, prefix+"resources", old.get("resources", []))
    elif category in {"Расходник", "Свиток", "Артефакт", "Реликвия", "Прочее"} or old.get("use_ability"):
        choices = {key: label for key, label in ability_names.items() if definitions[key]["activation"] == "active"}
        use = ui._pick("Способность расходника", {None: "Без способности", **choices}, prefix+"use", old.get("use_ability"))
        if use:
            charges = ui._count("Заряды экземпляра", prefix+"charges", old.get("charges", 0))
    if not slot and not charges:
        stack = ui._input(st.checkbox, "Складывать в стопки", value=old.get("stackable", False), key=prefix+"stack")
    record = dict(name=name, description=description, category=category, slot=slot, rarity=rarity, price=price,
                  min_level=minimum, bonuses=bonuses, scaling=scaling, abilities=ability_ids, resources=resource_ids,
                  use_ability=use, charges=charges, stackable=stack)
    metadata = ui._generation_metadata(prefix+"generation:", old.get("metadata", {}))
    if metadata:
        record["metadata"] = metadata
    with st.container(border=True):
        level = ui._count("Уровень предпросмотра", prefix+"preview", 1, 1, a.MAX_LEVEL)
        try:
            items._bonuses(bonuses, scaling)
            _show_bonuses(items._scale(bonuses, scaling, level, {}))
        except ValueError as exc:
            st.warning(str(exc))
        _properties(data, record, level=level)
    related = {key: ability_names[key] for key in (ability_ids or ([use] if use else []))}
    link = ui._pick("Открыть связанную способность", {None: "Новая способность", **related}, prefix+"link")
    st.button("Перейти в конструктор способностей", key=prefix+"open", on_click=_open_ability, args=(campaign, link))
    if ui._button("Сохранить шаблон", key=prefix+"save", disabled=locked):
        ui._commit(write, prefix, seen, items.put_template, record, template_id=ident or None, update=bool(ident),
                   result=root+"show")
    if ident:
        st.caption("Изменения шаблона действуют на новые экземпляры.")
        copy = _text("Название копии", prefix+"copy-name", old["name"]+" (копия)")
        if ui._button("Копировать шаблон", key=prefix+"copy", disabled=locked):
            ui._commit(write, prefix, seen, items.copy_template, ident, name=copy, result=root+"show")
        recipients = ui._many("Получатели", owners, prefix+"recipients")
        qty = ui._count("Количество на персонажа", prefix+"qty", 1, 1, 100)
        if ui._button("Выдать предмет", key=prefix+"grant", disabled=locked or not recipients):
            ui._commit(write, prefix, seen, items.grant_items, recipients, {ident: qty})


def _show_bonuses(values):
    if values:
        st.caption(" · ".join(f"{key}: {value:+g}" for key, value in values.items()))


def describe_instance(data, item, level):
    meta = item[items.INSTANCE]
    spec = meta["snapshot"]
    st.caption(f"{spec['category']} · {spec['rarity']} · Требуемый уровень {spec['min_level']}")
    if spec["charges"]:
        st.caption(f"Заряды предмета · {meta['charges_left']}/{spec['charges']}")
    if spec["slot"]:
        from kalista_growth import effective_item

        _show_bonuses(items.instance_bonuses(item, effective_item(item, level=level)["bonuses"], level))
    _properties(data, spec, states=meta["states"], level=level)


def render_consumable(data, identity, character_id, item, key, apply):
    import kalista_engine as e
    from kalista_ability_ui import _condition_uses_target, _labels
    from kalista_characters import get_character
    from kalista_items import use_problem

    actor = e.participant(data, get_character(data, character_id).combat_token)
    describe_instance(data, item, items._level(actor))
    ability_id = item["custom_item"]["snapshot"]["use_ability"]
    target = None
    if not ability_id:
        return
    definition = data["custom_abilities"]["abilities"][ability_id]
    if (_condition_uses_target(definition["conditions"]) or any(
            {"target", "selected"}.intersection([effect["target"]] if "target" in effect else definition["targets"])
            for effect in definition["effects"])):
        candidates = {token: actor["name"] for token, actor in e.participants(data)
                      if actor[e.hp_fields(actor)[0]] > 0 and token not in data.get("turn_excluded", ())}
        valid = {token: name for token, name in candidates.items()
                 if not use_problem(data, identity, character_id, item["id"], token)}
        if valid:
            labels = {None: "Цель не выбрана", **_labels(valid)}
            target = st.selectbox("Цель расходника", list(labels), format_func=labels.__getitem__, key=key+"_target")
    problem = use_problem(data, identity, character_id, item["id"], target)
    if problem:
        st.caption(problem)
    if st.button("Применить", key=key, disabled=bool(problem)):
        apply(item["id"], target)


def show_sets(data, actor):
    worn = {item[items.INSTANCE]["template"] for item in items._equipped(actor)}
    for record in items._catalog(data)["sets"].values():
        count = len(worn.intersection(record["parts"]))
        owned = any(row.get(items.INSTANCE, {}).get("template") in record["parts"]
                    for row in items._rows(actor, "equipment"))
        if owned:
            with st.container(border=True):
                st.markdown(f"**{record['name']} · {count}/{len(record['parts'])}**")
                st.write(record.get("description", ""))
                for tier in record["tiers"]:
                    st.write(f"{tier['count']} частей · {'Активен' if count >= tier['count'] else 'Неактивен'}")
                    _show_bonuses(items._scale(tier["bonuses"], tier["scaling"], items._level(actor), {}))
                    _properties(data, tier, level=items._level(actor))


def _sets(data, records, templates, root, revision, write):
    ident = ui._pick("Комплект", {**NEW, **ui._names(records)}, root+"pick")
    old = records.get(ident, {})
    prefix = f"{root}{ident}:"
    seen = ui._form_revision(prefix, revision)
    name = _text("Название комплекта", prefix+"name", old.get("name", ""))
    desc = _text("Описание комплекта", prefix+"desc", old.get("description", ""), multiline=True)
    parts = ui._many("Части комплекта", ui._names({key: row for key, row in templates.items() if row["slot"]}),
                     prefix+"parts", old.get("parts", []))
    existing = {row["count"]: row for row in old.get("tiers", [])}
    counts = ui._many("Пороги надетых частей", {n: str(n) for n in range(1, len(parts)+1)},
                      prefix+"tiers", existing)
    definitions, resources = _ability_catalog(data)
    tiers = []
    for count in sorted(counts):
        row = existing.get(count, {})
        key = f"{prefix}tier:{count}:"
        with st.expander(f"Бонус за {count} частей"):
            bonuses, scaling = _bonuses(key, row.get("bonuses", {}), row.get("scaling", {}))
            ability_ids = ui._many("Способности порога", ui._names(definitions), key+"abilities", row.get("abilities", []))
            resource_ids = ui._many("Ресурсы порога", resources, key+"resources", row.get("resources", []))
            tiers.append(dict(count=count, bonuses=bonuses, scaling=scaling, abilities=ability_ids, resources=resource_ids))
    if ui._button("Сохранить комплект", key=prefix+"save", disabled=data["combat_active"] or seen != revision):
        ui._commit(write, prefix, seen, items.put_set, dict(name=name, description=desc, parts=parts, tiers=tiers),
                   set_id=ident or None, update=bool(ident))


def _instances(data, owners, root, revision, write):
    if not owners:
        st.info("Добавьте персонажа со стандартным листом.")
        return
    owner = ui._pick("Владелец предметов", owners, root+"owner")
    actor = data["characters"][owner]
    level_now = items._level(actor)
    records = {row["id"]: row for group in ("equipment", "inventory")
               for row in items._rows(actor, group) if items.INSTANCE in row}
    if not records:
        st.info("У персонажа пока нет пользовательских предметов.")
        return
    ident = ui._pick("Экземпляр предмета", ui._names(records), root+owner+":item")
    prefix = f"{root}{owner}:{ident}:"
    seen = ui._form_revision(prefix, revision)
    item = records[ident]
    meta = item[items.INSTANCE]
    spec = meta["snapshot"]
    name = _text("Индивидуальное название", prefix+"name", item["name"])
    quantity = ui._count("Количество в стопке", prefix+"qty", item["qty"], maximum=10**12) if "qty" in item else None
    charges = ui._count("Оставшиеся заряды", prefix+"charges", meta["charges_left"],
                        maximum=spec["charges"]) if spec["charges"] else None
    overrides = {}
    for key, value in spec["bonuses"].items():
        if ui._input(st.checkbox, f"Переопределить · {key}", value=key in meta["overrides"], key=prefix+key+"?"):
            overrides[key] = ui._input(st.number_input, key, value=float(meta["overrides"].get(key, value)), key=prefix+key)
    describe_instance(data, item, level_now)
    if spec["slot"]:
        from kalista_growth import effective_item

        level = ui._count("Уровень для индивидуального предпросмотра", prefix+"preview",
                          level_now, 1, a.MAX_LEVEL)
        base = effective_item(item, level=level)["bonuses"]
        _show_bonuses(items._scale(base, spec["scaling"], level, overrides))
    if ui._button("Сохранить экземпляр", key=prefix+"save", disabled=data["combat_active"] or seen != revision):
        ui._commit(write, prefix, seen, items.configure_instance, owner, ident, name=name, quantity=quantity,
                   charges_left=charges, overrides=overrides)
    if spec["stackable"]:
        others = {key: row for key, row in records.items() if key != ident and row[items.INSTANCE] == meta}
        if others:
            other = ui._pick("Вторая стопка", ui._names(others), prefix+"merge-with")
            if ui._button("Объединить стопки", key=prefix+"merge", disabled=data["combat_active"] or seen != revision):
                ui._commit(write, prefix, seen, items.merge_stacks, owner, ident, other)


def _loot(data, templates, owners, root, revision, write):
    tables = loot.catalog(data)["tables"]
    names = ui._names(tables)
    item_names = ui._names(templates)
    ident = ui._pick("Таблица добычи", {**NEW, **names}, root+"table")
    row = tables.get(ident, {})
    prefix = f"{root}table:{ident}:"
    seen = ui._form_revision(prefix, revision)
    locked = seen != revision
    name = _text("Название таблицы", prefix+"name", row.get("name", ""))
    rolls = ui._count("Случайные броски", prefix+"rolls", row.get("rolls", 1), maximum=20)
    empty = ui._count("Вес пустого результата", prefix+"empty", row.get("empty_weight", 0), maximum=10000)
    st.caption("На каждом броске вес делится на сумму всех весов, включая пустой результат. Гарантированные строки выдаются один раз.")
    entries = row.get("entries", [])
    result = []
    if item_names:
        count = ui._count("Строки таблицы", prefix+"count", len(entries) or 1, maximum=100)
        for i in range(count):
            entry = entries[i] if i < len(entries) else {}
            key = f"{prefix}row:{i}:"
            with st.expander(f"Награда {i+1}"):
                template = ui._pick("Предмет добычи", item_names, key+"item", entry.get("item"))
                guaranteed = ui._input(st.checkbox, "Гарантированная", value=entry.get("guaranteed", False), key=key+"sure")
                weight = 0 if guaranteed else ui._count("Вес", key+"weight", entry.get("weight") or 1, 1, 10000)
                low = ui._count("Минимум предметов", key+"min", entry.get("minimum", 1), 1, loot.MAX_UNITS)
                high = ui._count("Максимум предметов", key+"max", entry.get("maximum", 1), 1, loot.MAX_UNITS)
                result.append(dict(item=template, guaranteed=guaranteed, weight=weight, minimum=low, maximum=high))
    if ui._button("Сохранить таблицу", key=prefix+"save", disabled=locked or data["combat_active"]):
        ui._commit(write, prefix, seen, loot.put_table,
                   dict(name=name, rolls=rolls, empty_weight=empty, entries=result), table_id=ident or None)
    if ident and ui._button("Бросить добычу", key=prefix+"roll", disabled=locked):
        ui._commit(write, prefix, seen, loot.roll_table, ident)
    if tables:
        with st.expander("Привязать таблицу к награде"):
            key = root+"bind:"
            seen_binding = ui._form_revision(key, revision)
            kind = ui._pick("Источник награды", {"enemies": "Противник кампании", "templates": "Шаблон противника сценария", "scenes": "Сцена сценария"}, key+"kind")
            targets = ui._labels(loot.reward_targets(data, kind))
            if targets:
                target = ui._pick("Выберите источник", targets, key+kind)
                table = ui._pick("Таблица награды", {None: "Без таблицы", **names}, key+target+":table",
                                 loot.catalog(data)[loot.binding_group(kind)].get(target))
                if ui._button("Сохранить привязку", key=key+"save",
                              disabled=data["combat_active"] or seen_binding != revision):
                    ui._commit(write, key, seen_binding, loot.bind_table, kind, target, table)
            else:
                st.caption("Подходящих источников нет.")
    for source, draft in loot.catalog(data)["drafts"].items():
        if draft["status"] != "pending":
            continue
        key = f"{root}draft:{source}:"
        with st.expander("На выдачу · "+names.get(draft["table"], "Экипировка и монеты"), expanded=True):
            seen_draft = ui._form_revision(key, revision)
            st.caption("До подтверждения инвентарь не меняется.")
            selected = ui._many("Результат броска", item_names, key+"items", draft["rows"])
            rows = {template: ui._count("Количество · "+item_names[template], key+template,
                                        draft["rows"].get(template, 1), 1, loot.MAX_UNITS)
                    for template in selected}
            equipment = None
            if "equipment" in draft:
                from kalista_enemy_drops import pending_items

                found = pending_items(data, draft)
                equipment = ui._many("Выпавшая экипировка", ui._names(found), key+"equipment", list(found))
                if owners:
                    equipment = {ident: ui._pick("Кому · "+found[ident]["name"],
                                  {"": "Общий получатель", **owners}, key+"gear-owner:"+ident)
                                 for ident in equipment}
                for ident in equipment:
                    describe_instance(data, found[ident], found[ident].get("growth", {}).get("last_level", 1))
            currency = None
            if "currency" in draft:
                currency = {field: ui._count(label, key+field, draft["currency"].get(field, 0), maximum=10**12)
                            for field, label in (("gold", "Золото"), ("silver", "Серебро"), ("copper", "Медь"))}
            recipient = ui._pick("Получатель добычи", owners, key+"recipient") if owners else None
            if ui._button("Подтвердить добычу", key=key+"issue",
                          disabled=seen_draft != revision or not recipient or data["combat_active"]):
                if isinstance(equipment, dict):
                    equipment = {ident: owner or recipient for ident, owner in equipment.items()}
                ui._commit(write, key, seen_draft, loot.resolve, source, recipient=recipient,
                           rows=rows, currency=currency, equipment=equipment)
            if ui._button("Отказаться от добычи", key=key+"discard", disabled=seen_draft != revision):
                ui._commit(write, key, seen_draft, loot.resolve, source)


def render(data, identity, campaign, revision, write):
    catalog = items.list_catalog(data, identity)
    owners = ui._labels({entry.character_id: entry.name for entry in list_characters(data)
                         if entry.character_id == HERO_ID or data["characters"][entry.character_id].get("sheet_profile")})
    root = f"{ui.EDIT_PREFIX}items:{campaign}:"
    st.header("Предметы")
    if data["combat_active"]:
        st.info("Шаблоны, комплекты и выдача редактируются вне боя.")
    view = ui._pick("Каталог", {"templates": "Шаблоны", "sets": "Комплекты", "instances": "Экземпляры",
                               "loot": "Таблицы добычи"}, root+"view")
    templates = catalog["templates"]
    if view == "templates":
        _templates(data, templates, owners, root, revision, write, campaign)
    elif view == "sets":
        _sets(data, catalog["sets"], templates, root+"set:", revision, write)
    elif view == "instances":
        _instances(data, owners, root+"instance:", revision, write)
    else:
        _loot(data, templates, owners, root+"loot:", revision, write)
