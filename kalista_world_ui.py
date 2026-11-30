"""Game-master forms and public views for the world overlay."""
from copy import deepcopy

import streamlit as st

import kalista_ability_ui as ui
import kalista_economy as eco
import kalista_engine as e
import kalista_items as items
import kalista_world as w
from kalista_characters import list_characters
from kalista_economy_ui import _input, _flag, _optional, _gate, _choices
from kalista_item_ui import _text
from kalista_interactive_map import view_location
from kalista_map_background import background

VIS = dict(public="Открыт", hidden="Скрыт", discovered="Обнаружен", gm="Только ведущему")
EVENTS = dict(quest="Исход квеста", scenario="Завершение сценария", victory="Победа над боссом",
              membership="Изменение членства", flag="Изменение флага")


def _publish(key, label, revision, write, operation, *args, disabled=False, **kwargs):
    slot = key+"revision"
    seen = st.session_state.setdefault(slot, revision)
    if seen != revision:
        if not any(draft.startswith(key) for draft in ui._values()):
            st.session_state[slot] = seen = revision
        else:
            st.warning("Кампания изменилась. Обновите форму перед сохранением.")
            if st.button("Обновить форму", key=key+label+":reload"):
                ui._clear(key)
                st.rerun()
    if ui._button(label, key=key+label, disabled=disabled or seen != revision):
        ui._commit(write, key, seen, operation, *args, **kwargs)


def _redirect(key, select):
    value = st.session_state.pop(key, None)
    if value:
        st.session_state.pop(select, None)
        ui._values()[select] = value


def _actors(data):
    return ui._labels({row.character_id: row.name for row in list_characters(data)})


def _scalar(key, previous):
    kind = {bool: "bool", str: "text", int: "integer", float: "number"}.get(type(previous), "bool")
    which = ui._pick("Тип значения", dict(bool="Логическое", integer="Целое", number="Дробное", text="Текст"),
                     key+"type", kind)
    if which == "bool":
        return _flag("Значение флага", key+"bool", previous if kind == which else False)
    if which == "text":
        return _text("Текст флага", key+"value", previous if kind == which else "")
    return _input("Число флага", key+which, previous if kind == which else (0. if which == "number" else 0))


def _conditions(data, key, previous):
    previous = previous or {}
    flags = w.model(data)["flags"]
    selected = ui._many("Проверяемые флаги", _choices(flags), key+"flags", previous.get("flags", {}))
    result = {}
    if selected:
        result["flags"] = {}
        for name in selected:
            st.caption(name)
            result["flags"][name] = _scalar(key+name+":", previous.get("flags", {}).get(name, flags[name]))
    scenes = data.get("scenario", {}).get("scenes", {})
    if scenes and (scene := _optional("Ранее открытая сцена", ui._names(scenes), key+"scene", previous.get("scene", ""))):
        result["scene"] = scene
    gate = _gate(data, key+"rep:", previous.get("reputation"))
    if gate:
        result["reputation"] = gate
    return result


def _locations(data, revision, write, key):
    state = w.model(data)
    records = state["locations"]
    _redirect(key+"recent", key+"pick")
    query = _text("Поиск локаций", key+"query").casefold()
    kind = _optional("Тип для фильтра", _choices(w.LOCATION_TYPES), key+"filter")
    labels = ui._labels({ident: row["name"] for ident, row in records.items()
                         if query in row["name"].casefold() and (not kind or row["kind"] == kind)})
    ident = ui._pick("Редактируемая локация", {"": "Новая локация", **labels}, key+"pick")
    old = records.get(ident, {})
    prefix = key+ident+":"
    name = _text("Название локации", prefix+"name", old.get("name", ""))
    category = ui._pick("Тип локации", _choices(w.LOCATION_TYPES), prefix+"kind", old.get("kind", "Локация"))
    row = dict(name=name, kind=category,
               description=_text("Открытое описание локации", prefix+"desc", old.get("description", ""), multiline=True),
               public=_flag("Локация открыта игрокам", prefix+"public", old.get("public", False)))
    with st.expander("Соседние определения и условия"):
        row["notes"] = _text("Закрытые заметки локации", prefix+"notes", old.get("notes", ""), multiline=True)
        economy = eco.component(data)
        for field, label, choices in (
                ("parent", "Родительская территория", ui._names({key: row for key, row in records.items() if key != ident})),
                ("region", "Существующий регион экономики", ui._names(economy["regions"]))):
            if selected := _optional(label, choices, prefix+field, old.get(field, "")):
                row[field] = selected
        for field, label, choices in (
                ("maps", "Карты локации", w._card_maps(data)),
                ("npcs", "NPC локации", {row["id"]: row["name"] for row in data["npcs"]}),
                ("merchants", "Торговцы локации", ui._names(economy["merchants"])),
                ("factions", "Фракции локации", ui._names(economy["factions"])),
                ("quests", "Квесты локации", ui._names(data.get("scenario", {}).get("quests", {})))):
            row[field] = ui._many(label, choices, prefix+field, old.get(field, []))
        row["condition"] = _conditions(data, prefix+"condition:", old.get("condition"))
    locked = data["combat_active"]
    _publish(prefix, "Сохранить локацию", revision, write, w.configure, "locations", row, ident or None,
             disabled=locked, result=key+"recent")
    if ident:
        if state["current"] == ident:
            st.caption("Текущая локация кампании")
        choices = {card: w._card_maps(data)[card] for card in old.get("maps", [])}
        card = _optional("Назначить фоном боя", choices, prefix+"battle-card")
        character = _optional("Участник условия доступа", _actors(data), prefix+"visitor")
        override = _flag("Открыть проход вручную", prefix+"override")
        _publish(prefix, "Перейти в локацию", revision, write, w.select_location, ident,
                 card=card or None, character=character or None, override=override, disabled=locked)
        if _flag("Подтверждаю удаление локации", prefix+"delete?"):
            _publish(prefix, "Удалить локацию", revision, write, w.delete_location, ident, disabled=locked)


def _maps(data, revision, write, root):
    state = w.model(data)
    cards = w._card_maps(data)
    _redirect(root+"recent", root+"pick")
    ident = ui._pick("Редактируемая карта", {"": "Загрузить фон", **ui._labels(cards)}, root+"pick")
    old = state["maps"].get(ident, {})
    key = root+ident+":"
    locked = data["combat_active"]
    settings = key+"settings:"
    if not ident or "image" in old:
        name = _text("Название карты", settings+"name", old.get("name", ""))
        upload = st.file_uploader("Фоновое изображение", ["png", "jpg", "jpeg", "webp"], key=settings+"image", **ui._track(settings+"image"))
        ratio = _input("Метров на пиксель", settings+"scale", float(data["battle_maps"]["calibrations"].get(
            ident, {}).get("metres_per_pixel", 1)), .0001, 50.)
        public = _flag("Карта открыта игрокам", settings+"public", old.get("public", False))
        _publish(settings, "Сохранить карту мира", revision, write, w.save_map, name, ident=ident or None,
                 payload=upload.getvalue() if upload is not None else None, ratio=ratio, public=public,
                 disabled=locked, result=root+"recent")
    else:
        public = _flag("Карта открыта игрокам", settings+"public", old.get("public", True))
        _publish(settings, "Сохранить видимость карты", revision, write, w.map_visibility, ident, public, disabled=locked)
    if not ident:
        return
    if backdrop := background(data, ident, uncalibrated=True):
        st.caption(f"{backdrop['width']} × {backdrop['height']} пикселей")
        view_location(data, ident, key+"view")
    objects = state["objects"].get(ident, {})
    target = ui._pick("Объект карты", {"": "Новый объект", **ui._names(objects)}, key+"object")
    row = objects.get(target, {})
    edit = key+target+"object:"
    name = _text("Название объекта", edit+"name", row.get("name", ""))
    kind = ui._pick("Тип объекта", _choices(w.KINDS), edit+"kind", row.get("kind", w.KINDS[0]))
    visibility = ui._pick("Видимость объекта", VIS, edit+"visibility", row.get("visibility", "hidden"))
    coord = row.get("position", [0., 0.])
    record = dict(name=name, kind=kind, visibility=visibility,
                  position=[_input(f"{axis}, м", edit+axis, float(coord[n]), -1000000., 1000000.)
                            for n, axis in enumerate(("X", "Y"))],
                  description=_text("Описание объекта", edit+"description", row.get("description", "")))
    if kind in {"Зона", "Преграда"}:
        second = row.get("second", [coord[0]+2, coord[1]-2])
        record["second"] = [_input(f"Конец · {axis}, м", edit+axis+"end", float(second[n]), -1000000., 1000000.)
                            for n, axis in enumerate(("X", "Y"))]
        if kind == "Преграда":
            record["movement"] = _flag("Блокирует движение", edit+"movement", row.get("movement", True))
            record["attacks"] = _flag("Блокирует атаки", edit+"attacks", row.get("attacks", True))
    if kind == "NPC":
        choices = {row["id"]: row["name"] for row in data["npcs"]}
        if npc := _optional("NPC на карте", choices, edit+"npc", row.get("npc", "")):
            record["npc"] = npc
    if kind in {"Переход", "Вход", "Выход"}:
        if loc := _optional("Связанная локация", ui._names(state["locations"]), edit+"destination", row.get("location", "")):
            record["location"] = loc
    _publish(edit, "Сохранить объект карты", revision, write, w.put_object, ident, record, target or None, disabled=locked)
    if target:
        if destination := row.get("location"):
            _publish(edit, "Перейти к связанной локации", revision, write, w.select_location, destination, disabled=locked)
        _publish(edit, "Удалить объект карты", revision, write, w.delete_object, ident, target, disabled=locked)
    from kalista_map_background import map_id

    if map_id(data) == ident:
        with st.expander("Расстановка боевых участников"):
            actors = {token: e.participant_label(data, token) for token, _ in e.participants(data)}
            token = ui._pick("Фигурка", actors, key+"actors")
            current = data["positions"].get(token, [0., 0.])
            xy = [_input(f"Фигурка · {axis}, м", key+token+axis, float(current[index]), -1000000., 1000000.)
                  for index, axis in enumerate(("X", "Y"))]
            _publish(key+token, "Применить расстановку", revision, write, w.place_actors, {token: xy}, disabled=locked)


def _npcs(data, revision, write, key):
    state = w.model(data)
    npcs = {row["id"]: row for row in data["npcs"]}
    query = _text("Поиск NPC", key+"search").casefold()
    _redirect(key+"recent", key+"pick")
    ident = ui._pick("NPC для редактирования", {"": "Новый NPC", **ui._names({
        ref: row for ref, row in npcs.items() if query in row["name"].casefold()})}, key+"pick")
    old, meta = npcs.get(ident, {}), state["npcs"].get(ident, {})
    edit = key+ident+":"
    record = {}
    for field, label in (("name", "Имя NPC"), ("description", "Описание NPC"), ("role", "Роль NPC"),
                         ("public_notes", "Открытые сведения NPC"), ("gm_notes", "Закрытые заметки NPC")):
        record[field] = _text(label, edit+field, old.get(field, ""))
    annotated = dict(public=_flag("NPC известен игрокам", edit+"public", meta.get("public", False)),
                     status=_text("Текущий статус NPC", edit+"status", meta.get("status", "")))
    for field, label, choices in (("location", "Локация NPC", ui._names(state["locations"])),
                                 ("faction", "Фракция NPC", ui._names(eco.component(data)["factions"])),
                                 ("enemy", "Боевой шаблон противника", ui._names(data.get("enemy_templates", {}).get("templates", {})))):
        if value := _optional(label, choices, edit+field, meta.get(field, "")):
            annotated[field] = value
    with st.expander("Связи NPC"):
        record["character_id"] = _optional("Готовый лист персонажа", _actors(data), edit+"sheet", old.get("character_id", ""))
        record["side"] = ui._pick("Сторона в бою", _choices(("Нейтральный", "Союзник", "Враг")), edit+"side",
                                  old.get("side", "Нейтральный"))
        for field, label, choices in (("quests", "Квесты NPC", ui._names(data.get("scenario", {}).get("quests", {}))),
                                      ("merchants", "Торговцы и услуги NPC", ui._names(eco.component(data)["merchants"]))):
            annotated[field] = ui._many(label, choices, edit+field, meta.get(field, []))
        if ident:
            personal = eco.component(data)["reputation"]
            scores = {row.name: personal.get(row.character_id, {}).get("npc:"+ident, 0) for row in list_characters(data)}
            if scores:
                st.caption("Отношения NPC меняются в разделе «Фракции и репутация».")
                st.json(scores, expanded=False)
    locked = data["combat_active"]
    _publish(edit, "Сохранить NPC мира", revision, write, w.put_npc, record, annotated, ident=ident or None,
             disabled=locked, result=key+"recent")
    if ident:
        _publish(edit, "Копировать NPC", revision, write, w.put_npc, {**record, "name": record["name"]+" (копия)"},
                 annotated, copy_from=ident, disabled=locked, result=key+"recent")


def _reward(data, key, old):
    from kalista_item_loot import catalog

    result = dict(xp=_input("Опыт", key+"xp", old.get("xp", 0), 0),
                  currency=_input("Монеты в меди", key+"currency", old.get("currency", 0), 0))
    choices = ui._names(items._catalog(data)["templates"])
    chosen = ui._many("Предметы награды", choices, key+"items", old.get("items", {}))
    result["items"] = {ident: _input("Количество · "+choices[ident], key+"qty:"+ident,
                                    old.get("items", {}).get(ident, 1), 1, 100) for ident in chosen}
    for field, label, records in (
            ("loot", "Таблицы добычи", catalog(data)["tables"]),
            ("abilities", "Назначить способности", items._abilities(data)["abilities"]),
            ("resources", "Назначить ресурсы", items._abilities(data)["resources"]),
            ("locations", "Открыть локации", w.model(data)["locations"]),
            ("scenes", "Открыть сцены", data.get("scenario", {}).get("scenes", {}))):
        result[field] = ui._many(label, ui._names(records), key+field, old.get(field, []))
    target_names = eco._targets(data)
    selected = ui._many("Цели репутационной награды", target_names, key+"rep", old.get("reputation", {}))
    result["reputation"] = {ident: _input("Изменение · "+target_names[ident], key+"rep:"+ident,
                                         old.get("reputation", {}).get(ident, 0)) for ident in selected}
    ranks = eco.component(data)["factions"]
    selected = ui._many("Изменить членство во фракциях", ui._names(ranks), key+"ranks", old.get("memberships", {}))
    result["memberships"] = {ident: ui._pick("Новое звание · "+ranks[ident]["name"],
                              {"": "Без звания", None: "Исключить", **_choices(ranks[ident].get("ranks", []))},
                              key+"rank:"+ident, old.get("memberships", {}).get(ident, "")) for ident in selected}
    flags = w.model(data)["flags"]
    selected = ui._many("Изменить флаги мира", _choices(flags), key+"flags", old.get("flags", {}))
    result["flags"] = {}
    for ident in selected:
        st.caption(ident)
        result["flags"][ident] = _scalar(key+"flag:"+ident+":", old.get("flags", {}).get(ident, flags[ident]))
    return result


def _quest_config(data, key, existing):
    config = dict(kind=ui._pick("Тип задания", {"main": "Основное", "side": "Побочное"}, key+"kind",
                               existing.get("kind", "main")),
                  limit=_input("Максимум прохождений", key+"limit", existing.get("limit", 1), 1, 100))
    if actor := _optional("Личное задание для", _actors(data), key+"actor", existing.get("character", "")):
        config["character"] = actor
    for field, label in (("open", "Условия открытия задания"), ("complete", "Условия успешного завершения")):
        with st.expander(label):
            config[field] = _conditions(data, key+field+":", existing.get(field))
    previous = existing.get("stages", {})
    count = _input("Число этапов", key+"stages", len(previous) or 1, 0, 30)
    ids = list(previous)[:count]
    while len(ids) < count:
        index = len(ids)+1
        while f"stage-{index}" in ids:
            index += 1
        ids.append(f"stage-{index}")
    config["stages"] = {}
    for index, ident in enumerate(ids, 1):
        old = previous.get(ident, {})
        prefix = key+ident+":"
        with st.expander(f"Этап {index}"):
            name = _text("Название этапа", prefix+"name", old.get("name", f"Этап {index}"))
            after = ui._many("После этапов", {stage: f"Этап {n+1}" for n, stage in enumerate(ids) if stage != ident},
                             prefix+"after", old.get("after", []))
            prev_goals = old.get("goals", {})
            amount = _input("Число целей", prefix+"count", len(prev_goals) or 1, 0, 30)
            goal_ids = list(prev_goals)[:amount]
            while len(goal_ids) < amount:
                n = len(goal_ids)+1
                while f"{ident}-goal-{n}" in goal_ids:
                    n += 1
                goal_ids.append(f"{ident}-goal-{n}")
            goals = {}
            for n, goal in enumerate(goal_ids, 1):
                record = prev_goals.get(goal, {})
                inner = prefix+goal+":"
                goals[goal] = dict(name=_text(f"Цель {n}", inner+"name", record.get("name", "")),
                                   optional=_flag(f"Цель {n} необязательна", inner+"optional", record.get("optional", False)),
                                   public=_flag(f"Цель {n} открыта", inner+"public", record.get("public", True)))
            config["stages"][ident] = dict(name=name, after=after, goals=goals)
    previous = existing.get("outcomes", {})
    count = _input("Число исходов", key+"outcomes", len(previous) or 2, 1, 20)
    options = list(previous)[:count]
    while len(options) < count:
        n = len(options)+1
        while f"outcome-{n}" in options:
            n += 1
        options.append(f"outcome-{n}")
    config["outcomes"] = {}
    for index, ident in enumerate(options, 1):
        row = previous.get(ident, {})
        prefix = key+ident+":"
        with st.expander(f"Исход {index}"):
            status = ui._pick("Итог задания", _choices((w.SUCCESS, w.FAILURE)), prefix+"status",
                              row.get("status", w.SUCCESS if index == 1 else w.FAILURE))
            name = _text("Название исхода", prefix+"name", row.get("name", status))
            config["outcomes"][ident] = dict(name=name, status=status,
                                             condition=_conditions(data, prefix+"conditions:", row.get("condition")),
                                             reward=_reward(data, prefix+"reward:", row.get("reward", {})))
    return config


def _quests(data, revision, write, root):
    definition = data.get("scenario")
    if not definition:
        st.info("Установите сценарий, чтобы добавить квесты в его журнал.")
        return
    _redirect(root+"recent", root+"pick")
    ident = ui._pick("Квест сценария", {"": "Новый квест", **ui._names(definition["quests"])}, root+"pick")
    key = root+ident+":"
    old = w.model(data)["quests"].get(ident, {})
    view = ui._pick("Раздел квеста", {"progress": "Прохождение", "setup": "Настройка"}, key+"view",
                    "progress" if old else "setup") if old else "setup"
    locked = data["combat_active"]
    if view == "setup":
        if not ident:
            name = _text("Название квеста", key+"name")
            description = _text("Описание квеста", key+"description", multiline=True)
            scene = ui._pick("Сцена квеста", ui._names(definition["scenes"]), key+"scene")
        config = _quest_config(data, key, old)
        if ident:
            _publish(key, "Сохранить цели и исходы", revision, write, w.configure, "quests", config, ident, disabled=locked)
        else:
            _publish(key, "Создать квест мира", revision, write, w.create_quest, name, description, scene, config,
                     disabled=locked, result=root+"recent")
        return
    runs = data["scenario_progress"].get("quest_runs", {}).get(ident, [])
    run = w._active_run(data, ident)
    st.caption(f"Прохождений · {len(runs)} из {old.get('limit', 1)}")
    override = _flag("Разрешить вручную", key+"override")
    if not run:
        _publish(key, "Начать прохождение", revision, write, w.change_quest, ident, "start", override=override,
                 disabled=locked or len(runs) >= old.get("limit", 1))
    else:
        goals = {key: goal["name"] for stage in old["stages"].values() for key, goal in stage["goals"].items()}
        for stage in old["stages"].values():
            st.write(stage["name"])
            for goal, record in stage["goals"].items():
                st.caption(("✓ " if goal in run["checked"] else "○ ") + record["name"])
        if goals:
            chosen = ui._pick("Отметить цель", ui._labels(goals), key+"goal")
            checked = _flag("Цель выполнена", key+chosen+"done", chosen in run["checked"])
            _publish(key, "Записать прогресс цели", revision, write, w.change_quest, ident, "goal",
                     goal=chosen, checked=checked, override=override, disabled=locked)
        result = ui._pick("Выбранный исход", ui._names(old["outcomes"]), key+"outcome")
        _publish(key, "Завершить выбранным исходом", revision, write, w.change_quest, ident, "finish",
                 outcome=result, override=override, disabled=locked)
    if runs:
        with st.expander("История прохождений"):
            for index, item in enumerate(runs, 1):
                name = old["outcomes"][item["outcome"]]["name"] if item["outcome"] else "В процессе"
                st.write(f"Прохождение {index} · {name}")


def _flags(data, revision, write, key):
    state = w.model(data)
    ref = ui._pick("Флаг мира", {"": "Новый флаг", **_choices(state["flags"])}, key+"pick")
    prefix = key+ref+":"
    ident = ref or _text("Ключ флага", prefix+"name")
    value = _scalar(prefix, state["flags"].get(ref, False))
    _publish(prefix, "Записать флаг мира", revision, write, w.set_flag, ident, value)


def _routes(data, revision, write, key):
    definition = data.get("scenario", {})
    scenes = definition.get("scenes", {})
    sources = {ident: row for ident, row in scenes.items() if row["transitions"]}
    if not sources:
        st.info("Добавьте переходы в конструкторе сценария.")
        return
    routes = w.model(data)["routes"]
    ident = ui._pick("Правило мира для перехода", {"": "Новое правило", **{
        key: f"{scenes[row['from']]['name']} → {scenes[row['to']]['name']}" for key, row in routes.items()}}, key+"pick")
    old = routes.get(ident, {})
    prefix = key+ident+":"
    source = ui._pick("Откуда", ui._names(sources), prefix+"from", old.get("from"))
    destinations = {row["to"]: scenes[row["to"]]["name"] for row in sources[source]["transitions"]}
    target = ui._pick("Куда", destinations, prefix+source+":to", old.get("to"))
    record = {"from": source, "to": target, "condition": _conditions(data, prefix+"condition:", old.get("condition"))}
    if chosen := _optional("Персонаж условия перехода", _actors(data), prefix+"character", old.get("character", "")):
        record["character"] = chosen
    _publish(prefix, "Сохранить условие перехода", revision, write, w.configure, "routes", record, ident or None)


def _when(time):
    day, local = divmod(time, 1440)
    hours, minutes = divmod(local, 60)
    return f"День {day+1} · {hours:02d}:{minutes:02d}"


def _calendar(data, revision, write, key):
    current = w.model(data)["time"]
    st.caption(_when(current))
    absolute = _flag("Установить дату и время", key+"absolute")
    day, remainder = divmod(current, 1440)
    if absolute:
        days = _input("Игровой день", key+"day", day+1, 1)
        hours = _input("Часы", key+"hour", remainder//60, 0, 23)
        minutes = _input("Минуты", key+"min", remainder%60, 0, 59)
        value = (days-1)*1440+hours*60+minutes
    else:
        value = _input("Продвинуть на минут", key+"forward", 60, 0)
    _publish(key, "Записать игровое время", revision, write, w.set_time, value, absolute=absolute,
             disabled=data["combat_active"])


def _chronicle(data, revision, write, key):
    state = w.model(data)
    query = _text("Поиск в летописи", key+"query").casefold()
    categories = sorted({row.get("category", "") for row in state["chronicle"] if row.get("category")})
    selected = _optional("Категория летописи", _choices(categories), key+"filter")
    rows = {n: row for n, row in enumerate(state["chronicle"])
            if query in row["title"].casefold() and (not selected or selected == row.get("category"))}
    ident = ui._pick("Запись летописи", {-1: "Новая запись", **{n: row["title"] for n, row in rows.items()}}, key+"pick")
    old = rows.get(ident, {})
    prefix = f"{key}{ident}:"
    row = dict(title=_text("Название записи летописи", prefix+"title", old.get("title", "")),
               text=_text("Описание события", prefix+"text", old.get("text", ""), multiline=True),
               category=_text("Категория события", prefix+"category", old.get("category", "")),
               consequences=_text("Последствия", prefix+"consequences", old.get("consequences", "")),
               public=_flag("Открыть запись игрокам", prefix+"public", old.get("public", False)))
    if old:
        row["time"] = old["time"]
    if location := _optional("Место события", ui._names(state["locations"]), prefix+"location", old.get("location", "")):
        row["location"] = location
    row["participants"] = ui._many("Участники события", _actors(data), prefix+"actors", old.get("participants", []))
    row["quests"] = ui._many("Связанные задания", ui._names(data.get("scenario", {}).get("quests", {})),
                           prefix+"quests", old.get("quests", []))
    _publish(prefix, "Сохранить запись летописи", revision, write, w.log_event, row, index=ident if ident >= 0 else None)
    with st.expander("Автоматические записи"):
        auto = {event: _flag(label, key+"auto:"+event, state["auto"].get(event, False)) for event, label in EVENTS.items()}
        _publish(key+"auto:", "Сохранить настройки летописи", revision, write, w.configure, "auto", auto,
                 disabled=data["combat_active"])


def render_gm(page, data, identity, campaign, revision, write):
    from kalista_abilities import _gm

    _gm(identity)
    key = f"{ui.EDIT_PREFIX}world:{campaign}:{page}:"
    st.header(page)
    if page == "Карты мира":
        _maps(data, revision, write, key)
    elif page == "Квесты мира":
        _quests(data, revision, write, key)
    elif page == "Летопись":
        _chronicle(data, revision, write, key)
    else:
        labels = {"locations": "Локации", "npcs": "NPC", "flags": "Флаги", "routes": "Условия переходов", "time": "Календарь"}
        section = ui._pick("Раздел мира", labels, key+"section")
        render = {"locations": _locations, "npcs": _npcs, "flags": _flags, "routes": _routes, "time": _calendar}
        render[section](data, revision, write, key+section+":")


def render_player(data, identity, character, section):
    state = w.public_state(data, identity, character)
    st.subheader(section)
    st.caption(_when(state["time"]))
    if section == "Летопись":
        for row in reversed(state["chronicle"]):
            with st.expander(row["title"]):
                st.caption(" · ".join(filter(None, [_when(row["time"]), row["location"], row["category"]])))
                st.write(row["text"])
                if row["consequences"]:
                    st.write(row["consequences"])
        return
    cards = state["locations"]
    location = ""
    if cards:
        location = ui._pick("Открытая локация", ui._names(cards), f"world-public:{character}:location")
        record = cards[location]
        st.write(record["description"])
        if record["maps"]:
            names = w._card_maps(data)
            card = ui._pick("Доступная карта", {ident: names[ident] for ident in record["maps"]},
                            f"world-public:{character}:{location}:map")
            view_location(data, card, f"public-world-map:{character}:{card}", public=True, character=character)
            for marker in w.visible_objects(data, card, public=True, character=character):
                if marker["kind"] != "Преграда":
                    st.write(marker["name"], marker["description"])
    for npc in state["npcs"]:
        if npc["location"] in {"", location}:
            with st.expander(npc["name"]):
                st.write(npc["description"], npc["info"])
                if npc["status"]:
                    st.caption(npc["status"])
    for quest in state["quests"]:
        with st.expander(quest["name"]):
            st.write(quest["status"], quest["desc"])
            for goal in quest.get("goals", []):
                st.write(("✓ " if goal["done"] else "○ ")+goal["name"])
