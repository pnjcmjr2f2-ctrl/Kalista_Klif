"""Streamlit forms for the scenario API."""
import json
from collections import Counter
from copy import deepcopy
from uuid import uuid4

import streamlit as st

import kalista_engine as e
import kalista_scenarios as core
from kalista_auth import session_identity
from kalista_characters import list_characters
from kalista_interactive_map import calibrate_map, tactical_map, view_location
from kalista_map_background import ROOT, catalog
from kalista_quests import STATUSES
from kalista_rarity import RARITIES
from kalista_storage import StaleState

DRAFTS_KEY = "_scenario_drafts"
SECTIONS = ("Общие сведения", "Сцены", "NPC", "Противники", "Карты",
            "Квесты и награды", "Переходы", "Прохождение")


def _pick(label, records, key, *, blank=None, current=None, names=None):
    labels = names if names is not None else {ident: row["name"] for ident, row in records.items()}
    if blank is not None:
        labels = {"": blank, **labels}
    values = list(labels)
    return st.selectbox(label, values, index=values.index(current) if current in labels else 0,
                        format_func=labels.__getitem__, key=key)


def _edit(draft, identity, operation, *args, **kwargs):
    try:
        operation(draft["definition"], identity, *args, **kwargs)
    except (ValueError, TypeError, KeyError, OSError) as exc:
        st.error(str(exc))
        return
    draft["epoch"] += 1
    st.rerun()


def _pack(definition, revision, base):
    return dict(definition=definition, revision=revision, base=deepcopy(base), epoch=0, widget_id=uuid4().hex)


def _general(data, identity, drafts, campaign, prefix, revision, commit):
    installed = data.get("scenario")
    draft = drafts.get(campaign)
    if draft is None:
        with st.form(prefix+"new"):
            name = st.text_input("Название сценария")
            description = st.text_area("Описание приключения")
            notes = st.text_area("Закрытые заметки сценария")
            if st.form_submit_button("Создать черновик"):
                try:
                    definition = core.new_scenario(identity, name, description, gm_notes=notes)
                    drafts[campaign] = _pack(definition, revision, installed)
                    st.rerun()
                except ValueError as exc:
                    st.error(str(exc))
        upload = st.file_uploader("Импорт описания приключения", type=["json"], key=prefix+"import")
        if upload is not None and st.button("Загрузить в черновик", key=prefix+"load"):
            try:
                if upload.size > 2_000_000:
                    raise ValueError("Описание превышает 2 МБ")
                decoded = json.loads(upload.getvalue().decode("utf-8-sig"))
                json.dumps(decoded, allow_nan=False)
                definition = core.copy_definition(decoded, identity)
                drafts[campaign] = _pack(definition, revision, installed)
                st.rerun()
            except (ValueError, TypeError, KeyError, OSError) as exc:
                st.error(f"Импорт отменён. {exc}")
        return
    definition = draft["definition"]
    key = f'{prefix}{draft["widget_id"]}:{draft["epoch"]}:'
    with st.form(key+"general"):
        name = st.text_input("Название сценария", definition["name"])
        description = st.text_area("Описание приключения", definition["description"])
        notes = st.text_area("Закрытые заметки сценария", definition["gm_notes"])
        if st.form_submit_button("Сохранить общие сведения"):
            _edit(draft, identity, core.update_description, name, description, notes)
    if definition["scenes"]:
        with st.form(key+"initial"):
            scene_id = _pick("Начальная сцена", definition["scenes"], key+"initial-choice",
                             blank="Выберите сцену", current=definition["initial_scene_id"])
            if st.form_submit_button("Назначить начальную сцену"):
                _edit(draft, identity, core.set_initial_scene, scene_id)
    with st.expander("Структура сценария", expanded=True):
        if not definition["scenes"]:
            st.info("Добавьте хотя бы одну сцену.")
        for scene in core.list_scenes(definition, identity):
            destinations = ", ".join(definition["scenes"][rule["to"]]["name"] for rule in scene["transitions"])
            st.write(f'{scene["name"]} · {len(scene["opponents"])} противников'
                     + (f' → {destinations}' if destinations else ' · завершение'))
    st.download_button("Экспорт описания приключения",
                       json.dumps(core.copy_definition(definition, identity), ensure_ascii=False, indent=2),
                       file_name="scenario.json", mime="application/json", key=key+"export")
    if draft["revision"] != revision:
        st.warning("Ревизия кампании изменилась. Для публикации обновите черновик.")
        if draft["base"] == installed and st.button("Обновить ревизию черновика", key=key+"rebase"):
            draft.update(revision=revision, epoch=draft["epoch"] + 1)
            st.rerun()
    label = "Опубликовать изменения" if installed else "Начать прохождение"
    confirmed = st.checkbox("Подтверждаю публикацию сценария", key=key+"confirmation")
    if st.button(label, key=key+"publish", type="primary", disabled=not confirmed):
        operation = core.revise_scenario if draft["base"] is not None else core.install_scenario
        if commit(draft["revision"], operation, definition):
            del drafts[campaign]
            st.rerun()
    if st.button("Закрыть черновик", key=key+"discard"):
        del drafts[campaign]
        st.rerun()


def _scene(data, draft, identity, prefix, key):
    definition = draft["definition"]
    ident = _pick("Сцена", definition["scenes"], prefix+"scene", blank="Новая сцена")
    scene = definition["scenes"].get(ident, {})
    names = {k: asset["name"] for asset in catalog() if (k := asset["id"]) in definition["maps"]}
    with st.form(key+ident+"scene"):
        name = st.text_input("Название сцены", scene.get("name", ""))
        location = st.text_input("Место", scene.get("location", ""))
        summary = st.text_area("Открытое описание", scene.get("summary", ""))
        notes = st.text_area("Закрытые заметки сцены", scene.get("gm_notes", ""))
        npc_ids = st.multiselect("NPC сцены", list(definition["npcs"]), default=scene.get("npc_ids", []),
                                 format_func=lambda key: definition["npcs"][key]["name"])
        quest_ids = st.multiselect("Квесты сцены", list(definition["quests"]), default=scene.get("quest_ids", []),
                                   format_func=lambda key: definition["quests"][key]["name"])
        map_id = _pick("Карта сцены", {}, key+ident+"map", names=names,
                       blank="Без карты", current=scene.get("map_id"))
        if not names:
            st.caption("Карту можно откалибровать в разделе «Карты».")
        fields = dict(location=location, summary=summary, gm_notes=notes,
                      npc_ids=npc_ids, quest_ids=quest_ids, map_id=map_id)
        if st.form_submit_button("Сохранить сцену"):
            if ident:
                _edit(draft, identity, core.update_scene, ident, name=name, **fields)
            else:
                _edit(draft, identity, core.create_scene, name, **fields)
    if not ident:
        return
    counts = Counter(row["template"] for row in scene["opponents"])
    with st.form(key+ident+"opponents"):
        numbers = {template: st.number_input(record["name"], min_value=0, max_value=50,
                                             value=counts[template], key=key+ident+template+"count")
                   for template, record in definition["enemies"].items()}
        if not numbers:
            st.caption("Добавьте шаблоны в разделе «Противники».")
        if st.form_submit_button("Сохранить состав столкновения"):
            # Preserve coordinates for retained figures.
            placements = []
            for template, number in numbers.items():
                existing = [row for row in scene["opponents"] if row["template"] == template]
                placements.extend(existing[:number])
                placements.extend({"template": template} for _ in range(number - len(existing)))
            _edit(draft, identity, core.update_scene, ident, opponents=placements)
    catalog_rows = [index for index, row in enumerate(scene["opponents"])
                    if "catalog_template" in definition["enemies"][row["template"]]]
    if catalog_rows:
        from kalista_item_loot import catalog as reward_catalog

        tables = reward_catalog(data)["tables"]
        choices = {"": "По шаблону", **{key: row["name"] for key, row in tables.items()}}
        with st.form(key+ident+"catalog-levels"):
            placements = deepcopy(scene["opponents"])
            for index in catalog_rows:
                row = placements[index]
                label = definition["enemies"][row["template"]]["name"]
                level = st.number_input(f"Уровень · {label} #{index+1} (0 — по шаблону)",
                                        0, e.MAX_LEVEL, row.get("level", 0))
                if level:
                    row["level"] = level
                else:
                    row.pop("level", None)
                old = row.get("loot_table", "")
                table = st.selectbox(f"Добыча · {label} #{index+1}", list(choices),
                                     index=list(choices).index(old) if old in choices else 0,
                                     format_func=choices.__getitem__)
                if table:
                    row["loot_table"] = table
                else:
                    row.pop("loot_table", None)
            if st.form_submit_button("Сохранить уровни и добычу столкновения"):
                _edit(draft, identity, core.update_scene, ident, opponents=placements)


def _npc(data, draft, identity, prefix, key):
    definition = draft["definition"]
    ident = _pick("Сюжетный NPC", definition["npcs"], prefix+"npc", blank="Новый NPC")
    npc = definition["npcs"].get(ident, {})
    characters = {entry.character_id: entry.name for entry in list_characters(data)}
    with st.form(key+ident+"npc"):
        name = st.text_input("Имя NPC", npc.get("name", ""))
        fields = {
            "role": st.text_input("Роль NPC", npc.get("role", "")),
            "location": st.text_input("Местонахождение", npc.get("location", "")),
            "description": st.text_area("Открытое описание NPC", npc.get("description", "")),
            "public_notes": st.text_area("Публичные сведения", npc.get("public_notes", "")),
            "biography": st.text_area("Биография NPC", npc.get("biography", "")),
            "gm_notes": st.text_area("Закрытые заметки NPC", npc.get("gm_notes", "")),
            "side": st.selectbox("Сторона", ("Нейтральный", "Союзник", "Враг"),
                                 index=("Нейтральный", "Союзник", "Враг").index(npc.get("side", "Нейтральный"))),
            "character_id": _pick("Лист персонажа", {}, key+ident+"link", names=characters,
                                  blank="Без листа", current=npc.get("character_id")),
        }
        if st.form_submit_button("Сохранить NPC"):
            _edit(draft, identity, core.put_npc, ident or uuid4().hex, name, update=bool(ident), **fields)


def _enemy(data, draft, identity, prefix, key):
    enemies = draft["definition"]["enemies"]
    ident = _pick("Шаблон противника", enemies, prefix+"enemy", blank="Новый шаблон")
    record = enemies.get(ident, {})
    form_key = key+ident+"enemy"
    from kalista_enemy_templates import definitions as enemy_catalog

    records = enemy_catalog(data)
    if records:
        with st.form(form_key+"catalog"):
            selected = st.selectbox("Расширенный шаблон каталога", list(records),
                                    index=list(records).index(record["catalog_template"])
                                    if record.get("catalog_template") in records else 0,
                                    format_func=lambda value: records[value]["name"])
            if st.form_submit_button("Подключить шаблон каталога"):
                _edit(draft, identity, core.put_enemy, ident or uuid4().hex,
                      {"name": records[selected]["name"], "catalog_template": selected}, update=bool(ident))
    if "catalog_template" in record:
        st.caption("Характеристики, способности и добыча берутся из каталога противников.")
        return
    with st.form(form_key):
        name = st.text_input("Имя противника", record.get("name", ""))
        description = st.text_area("Описание противника", record.get("description", ""))
        cols = st.columns(3)
        level = cols[0].number_input("Уровень противника", 1, e.MAX_LEVEL, record.get("level", 1))
        hp = cols[1].number_input("HP противника", 1, value=record.get("hp_max", 20))
        mana = cols[2].number_input("Мана противника", 0, value=record.get("mana_max", 0))
        armor = cols[0].number_input("Броня", 0, value=record.get("armor", 0))
        attack = cols[1].number_input("Атака", 0, value=record.get("attack_damage", 1))
        initiative = cols[2].number_input("Инициатива", 0, value=record.get("initiative", 1))
        dtype = st.selectbox("Тип атаки", e.DAMAGE_TYPES,
                             index=e.DAMAGE_TYPES.index(record.get("attack_type", "Физический")))
        rank = st.selectbox("Категория награды", ("Обычный", "Элитный", "Босс"),
                            index=2 if record.get("is_boss") else 1 if record.get("is_elite") else 0)
        resists = {element: cols[i % 3].number_input(element, value=float(record.get("resists", {}).get(element, 0)))
                   for i, element in enumerate(e.ELEMENTS)}
        existing_equipment = record.get("equipment", [])
        equipment = st.text_area("Снаряжение · по одному названию на строку",
                                 "\n".join(item["name"] for item in existing_equipment))
        if st.form_submit_button("Сохранить шаблон"):
            available = list(existing_equipment)
            equipment_items = []
            for line in equipment.splitlines():
                item_name = line.strip()
                if item_name:
                    item = next((entry for entry in available if entry["name"] == item_name), None)
                    if item is not None:
                        available.remove(item)
                    equipment_items.append(item if item is not None else {"name": item_name})
            candidate = {**record, "name": name, "description": description, "level": level, "hp": hp,
                         "hp_max": hp, "mana_current": mana, "mana_max": mana, "armor": armor,
                         "attack_damage": attack, "attack_type": dtype, "initiative": initiative,
                         "resists": resists, "is_elite": rank == "Элитный", "is_boss": rank == "Босс",
                         "equipment": equipment_items}
            _edit(draft, identity, core.put_enemy, ident or uuid4().hex, candidate, update=bool(ident))
    if ident:
        from kalista_player_ui import action_form

        actions = deepcopy(record.get("actions", []))
        e.validate_character_actions(actions)

        def save_actions(values):
            _edit(draft, identity, core.put_enemy, ident, dict(record, actions=values), update=True)

        for action in actions:
            with st.expander(action["name"]):
                action_form(None, action, actions, save_actions=save_actions, key_prefix=form_key)
        with st.expander("Добавить способность"):
            action_form(None, None, actions, save_actions=save_actions, key_prefix=form_key)


def _maps(data, draft, identity, prefix, key):
    definition = draft["definition"]
    assets = {row["id"]: row for row in catalog() if (ROOT / row["file"]).is_file()}
    if not assets:
        st.info("Библиотека карт пуста.")
        return
    ident = _pick("Карта из библиотеки", assets, prefix+"asset")
    key += ident + ":"
    config = definition["maps"].get(ident)
    asset = assets[ident]
    view_location(data, ident, key+"preview")
    calibration = config["calibration"] if config else {
        "first": [0., 0.], "second": [min(100., float(asset["width"])), 0.], "distance_m": 5.,
    }
    picked = calibrate_map(data, ident, key+"calibrate")
    first, second = picked or [calibration["first"], calibration["second"]]
    with st.form(key+"scale"):
        points = []
        for label, values in (("Первая точка", first), ("Вторая точка", second)):
            st.caption(label + " · пиксели")
            left, right = st.columns(2)
            points.append([left.number_input(label+" X", 0., float(asset["width"]), float(values[0])),
                           right.number_input(label+" Y", 0., float(asset["height"]), float(values[1]))])
        distance = st.number_input("Расстояние между точками (м)", .01, 100000., float(calibration["distance_m"]))
        if st.form_submit_button("Сохранить параметры карты"):
            _edit(draft, identity, core.put_map, ident, *points, distance,
                  walls=config["walls"] if config else (), update=bool(config))
    if config:
        from kalista_obstacle_ui import render_obstacles

        preview = dict(active_scene_id="", map_revision=draft["epoch"], battle_maps={
            "assignments": {"_table": ident}, "calibrations": {ident: config["calibration"]},
            "obstacles": {"map:"+ident: deepcopy(config["walls"])},
        })

        def save_walls(_label):
            _edit(draft, identity, core.put_map, ident, calibration["first"], calibration["second"],
                  calibration["distance_m"], walls=preview["battle_maps"]["obstacles"]["map:"+ident], update=True)

        render_obstacles(preview, save_walls, prefix=key+"scenario:")
    scenes = definition["scenes"]
    if scenes:
        st.subheader("Расстановка")
        scene_id = _pick("Сцена для расстановки", scenes, prefix+"placement-scene")
        _placements(data, draft, identity, prefix, key, scene_id)


def _placements(data, draft, identity, prefix, key, scene_id):
    definition = draft["definition"]
    scene = definition["scenes"][scene_id]
    preview, enemy_tokens = core.preview_scene(data, identity, definition, scene_id)
    actors = dict(e.participants(preview))
    missing = scene["positions"].keys() - actors.keys()
    if missing:
        st.warning("Некоторые позиции относятся к персонажам из другой кампании.")
        if st.button("Убрать позиции отсутствующих персонажей", key=key+scene_id+"remove-missing"):
            _edit(draft, identity, core.update_scene, scene_id,
                  positions={token: point for token, point in scene["positions"].items() if token not in missing})
    names = {token: actor["name"] for token, actor in actors.items()}
    for index, token in enumerate(enemy_tokens, 1):
        names[token] += f" · экземпляр {index}"
    key += scene_id
    token = _pick("Фигурка", {}, prefix+scene_id+"figure", names=names)
    destination = tactical_map(preview, token, key+"board", mode="setup", selected=token)

    def place(position):
        if token in enemy_tokens:
            opponents = deepcopy(scene["opponents"])
            opponents[enemy_tokens.index(token)]["position"] = position
            _edit(draft, identity, core.update_scene, scene_id, opponents=opponents)
        else:
            _edit(draft, identity, core.update_scene, scene_id, positions={**scene["positions"], token: position})

    if st.button("Сохранить положение с карты", key=key+"point"):
        place(destination)
    with st.form(key+token+"coordinates"):
        columns = st.columns(2)
        x = columns[0].number_input("X, м", value=float(preview["positions"][token][0]))
        y = columns[1].number_input("Y, м", value=float(preview["positions"][token][1]))
        if st.form_submit_button("Сохранить координаты"):
            place([x, y])


def _quests_rewards(draft, identity, prefix, key):
    definition = draft["definition"]
    ident = _pick("Квест", definition["quests"], prefix+"quest", blank="Новый квест")
    quest = definition["quests"].get(ident, {})
    with st.form(key+ident+"quest"):
        name = st.text_input("Название квеста", quest.get("name", ""))
        description = st.text_area("Описание квеста", quest.get("desc", ""))
        status = st.selectbox("Начальный статус", STATUSES, index=STATUSES.index(quest.get("status", "Ожидание")))
        visible = st.checkbox("Виден игрокам в связанной сцене", value=quest.get("visible", True))
        if st.form_submit_button("Сохранить квест"):
            _edit(draft, identity, core.put_quest, ident or uuid4().hex, name, description,
                  status=status, visible=visible, update=bool(ident))
    if not definition["scenes"]:
        return
    st.subheader("Награды сцены")
    scene = _pick("Сцена для награды", definition["scenes"], prefix+"reward-scene")
    rewards = definition["scenes"][scene]["rewards"]
    labels = {"": "Новая награда", **{str(i): item["name"] for i, item in enumerate(rewards)}}
    selected = _pick("Награда", {}, prefix+scene+"reward", names=labels)
    item = rewards[int(selected)] if selected else {}
    gear = item.get("gear") or {}
    use = item.get("use") or {}
    with st.form(key+scene+selected+"reward"):
        name = st.text_input("Название награды", item.get("name", ""))
        description = st.text_area("Описание награды", item.get("desc", ""))
        qty = st.number_input("Количество предметов", 1, 100, item.get("qty", 1))
        rarity = st.selectbox("Редкость", RARITIES, index=RARITIES.index(item.get("rarity", "Обычный")))
        kinds = {"": "Обычный предмет", "heal": "Лечение", "mana": "Мана", "shield": "Щит", "gear": "Снаряжение"}
        kind = _pick("Вид награды", {}, key+scene+selected+"reward-kind", names=kinds,
                     current="gear" if gear else use.get("kind"))
        strength = st.number_input("Сила расходника", 1, value=use.get("value", 1))
        from kalista_player_model import EQUIPMENT_SLOTS

        slot = st.selectbox("Ячейка снаряжения", EQUIPMENT_SLOTS,
                            index=EQUIPMENT_SLOTS.index(gear["slot"]) if gear.get("slot") in EQUIPMENT_SLOTS else 0)
        fields = {"Броня": "armor", "Атака": "attack", "Интеллект": "int", "Сила заклинаний": "spell_power"}
        bonuses = {field: st.number_input("Бонус · "+field, min_value=0,
                                         value=int(gear.get("ally_bonuses", {}).get(field, 0))) for field in fields}
        if st.form_submit_button("Сохранить награду"):
            result = dict(name=name, desc=description, type="Прочее", qty=qty, rarity=rarity, use=None)
            if kind == "gear":
                result.update(type="Снаряжение", gear={**gear, "slot": slot,
                              "ally_bonuses": {**gear.get("ally_bonuses", {}), **bonuses},
                              "root_bonuses": {**gear.get("root_bonuses", {}),
                                               **{fields[field]: value for field, value in bonuses.items()}}})
            elif kind:
                settings = use if use.get("kind") == kind else {}
                result.update(type="Расходник", use={**settings, "kind": kind, "value": strength})
            values = rewards + [result] if not selected else [
                result if index == int(selected) else old for index, old in enumerate(rewards)
            ]
            _edit(draft, identity, core.update_scene, scene, rewards=values)
    if selected and st.button("Удалить награду", key=key+"remove-reward"):
        _edit(draft, identity, core.update_scene, scene,
              rewards=[old for index, old in enumerate(rewards) if index != int(selected)])


def _transitions(draft, identity, prefix, key):
    definition = draft["definition"]
    scenes = definition["scenes"]
    if len(scenes) < 2:
        st.info("Для перехода нужны две сцены.")
        return
    source = _pick("Исходная сцена", scenes, prefix+"transition-source")
    possible = {ident: scene for ident, scene in scenes.items() if ident != source}
    target = _pick("Целевая сцена", possible, prefix+source+"transition-target")
    scene = scenes[source]
    rules = {rule["to"]: rule for rule in scene["transitions"]}
    for ident in rules:
        st.write("Переход в сцену «"+scenes[ident]["name"]+"»")
    rule = rules.get(target, {})
    with st.form(key+source+target+"transition"):
        wins = st.checkbox("Требуется победа", value=rule.get("victory", False), disabled=not scene["opponents"])
        quest = _pick("Условие квеста", definition["quests"], key+source+target+"condition",
                      blank="Без условия", current=rule.get("quest"))
        status = st.selectbox("Требуемый статус", STATUSES, index=STATUSES.index(rule.get("status", "Выполнен")))
        if st.form_submit_button("Сохранить переход"):
            rules[target] = {"to": target, "victory": wins, **({"quest": quest, "status": status} if quest else {})}
            _edit(draft, identity, core.update_scene, source, transitions=list(rules.values()))
    if target in rules and st.button("Удалить переход", key=key+"remove-transition"):
        del rules[target]
        _edit(draft, identity, core.update_scene, source, transitions=list(rules.values()))


def _progress(data, identity, prefix, revision, commit, loot):
    if "scenario" not in data:
        st.info("Начните прохождение в разделе «Общие сведения».")
        return
    definition = data["scenario"]
    progress = data["scenario_progress"]
    current = data["active_scene_id"]
    scene = definition["scenes"][current]
    key = f"{prefix}{revision}:"
    st.subheader(scene["name"])
    st.markdown(scene["summary"])
    if scene["gm_notes"]:
        st.write(scene["gm_notes"])
    for label, field in (("Посещены", "visited"), ("Завершены", "completed")):
        st.caption(label + " · " + (", ".join(definition["scenes"][ident]["name"] for ident in progress[field]) or "—"))
    for ident, outcome in progress["outcomes"].items():
        st.write(definition["scenes"][ident]["name"] + " · " + ("Победа" if outcome == "victory" else "Бой окончен"))
    if progress["finished"]:
        st.success("Сценарий завершён")
    else:
        if progress["quests"]:
            for ident, status in progress["quests"].items():
                st.caption(f'{definition["quests"][ident]["name"]} · {status}')
            ident = _pick("Квест прохождения", definition["quests"], key+"played-quest")
            with st.form(key+ident+"progress-quests"):
                status = st.selectbox("Статус квеста", STATUSES, index=STATUSES.index(progress["quests"][ident]),
                                      key=key+ident+"status")
                override = "economy" in data and st.checkbox("Разрешить квест вручную",
                                                               key=key+ident+"rep-override")
                if st.form_submit_button("Обновить статус квеста"):
                    if commit(revision, core.set_quest_status, ident, status, override):
                        st.rerun()
        if data["combat_active"]:
            st.info("Столкновение идёт. Продолжите на странице «Бой».")
            for npc_id in scene["npc_ids"]:
                npc = definition["npcs"][npc_id]
                if not npc.get("character_id") and not e.npc_battle_token(data, npc_id):
                    if st.button("Добавить в бой · " + npc["name"], key=key+"npc:"+npc_id):
                        if commit(revision, core.add_scene_npc, npc_id):
                            st.rerun()
        elif scene["opponents"] and current not in progress["outcomes"]:
            if st.button("Запустить столкновение", key=key+"start"):
                if commit(revision, core.start_encounter):
                    st.rerun()
        override = ("economy" in data or "world" in data) and st.checkbox("Разрешить переход по решению ведущего",
                                                      key=key+"transition-override")
        for destination, reasons in core.transition_options(data, identity, override):
            if reasons:
                st.caption(definition["scenes"][destination]["name"]+" · "+", ".join(reasons))
            elif st.button("Перейти · "+definition["scenes"][destination]["name"], key=key+destination):
                if commit(revision, core.transition, destination, override):
                    st.rerun()
        if not data["combat_active"] and not scene["transitions"]:
            confirmed = st.checkbox("Подтверждаю завершение приключения", key=key+"finish-confirm")
            if st.button("Завершить приключение", key=key+"finish", disabled=not confirmed):
                if commit(revision, core.finish_scenario):
                    st.rerun()
    loot(data)


def render(data, campaign, revision, commit, loot):
    identity = session_identity(st.session_state)
    if identity.role != "gm":
        st.error("Конструктор сценариев доступен ведущему")
        return
    prefix = f"scenario:{campaign}:"
    st.title("Сценарий")
    section = st.radio("Раздел сценария", SECTIONS, horizontal=True, key=prefix+"section")
    if section == "Прохождение":
        _progress(data, identity, prefix, revision, commit, loot)
        return
    drafts = st.session_state.setdefault(DRAFTS_KEY, {})
    draft = drafts.get(campaign)
    if draft is None and "scenario" in data:
        definition = data["scenario"]
        st.subheader(definition["name"])
        st.write(definition["description"])
        st.download_button("Экспорт описания приключения",
                           json.dumps(core.copy_definition(definition, identity), ensure_ascii=False, indent=2),
                           file_name="scenario.json", mime="application/json", key=prefix+"export-installed")
        if st.button("Редактировать сценарий", key=prefix+"open"):
            drafts[campaign] = _pack(core.copy_definition(definition, identity), revision, definition)
            st.rerun()
        return
    if section == "Общие сведения" or draft is None:
        _general(data, identity, drafts, campaign, prefix, revision, commit)
        return
    key = f'{prefix}{draft["widget_id"]}:{draft["epoch"]}:'
    try:
        if section == "Сцены":
            _scene(data, draft, identity, prefix, key)
        elif section == "NPC":
            _npc(data, draft, identity, prefix, key)
        elif section == "Противники":
            _enemy(data, draft, identity, prefix, key)
        elif section == "Карты":
            _maps(data, draft, identity, prefix, key)
        elif section == "Квесты и награды":
            _quests_rewards(draft, identity, prefix, key)
        elif section == "Переходы":
            _transitions(draft, identity, prefix, key)
    except (ValueError, TypeError, KeyError, OSError) as exc:
        st.error(str(exc))
