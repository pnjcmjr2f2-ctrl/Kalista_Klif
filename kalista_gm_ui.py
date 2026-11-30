"""Small game-master forms and shortcuts to the existing editors."""
import json

import streamlit as st

import kalista_abilities as abilities
import kalista_ability_ui as ui
import kalista_ability_runtime as runtime
import kalista_engine as engine
import kalista_gm as gm
import kalista_world as world
from kalista_characters import character_bindings
from kalista_economy_ui import _flag, _input, _optional
from kalista_item_ui import _text
from kalista_world_ui import _publish, _reward, _when


def _jump(page, campaign, section):
    st.session_state["page"] = page
    if page == "Мир" and section:
        key = f"{ui.EDIT_PREFIX}world:{campaign}:Мир:section"
        ui._values()[key] = section
        st.session_state.pop(key, None)
    if page == "Отряд" and section:
        st.session_state["_party_selected_id"] = section
    if page == "Способности" and section:
        root = f"{ui.EDIT_PREFIX}{campaign}:"
        for key, value in ((root+"section", "Назначения"), (root+"owner", section)):
            ui._values()[key] = value
            st.session_state.pop(key, None)


def _links(key, campaign, links):
    columns = st.columns(3)
    for index, (label, page, section) in enumerate(links):
        columns[index % 3].button(label, key=f"{key}link:{index}", on_click=_jump,
                                  args=(page, campaign, section), use_container_width=True)


def _summary(data, campaign, key, revision, dirty):
    from kalista_item_loot import catalog

    state = world.model(data)
    scene = engine.scene_record(data, data["active_scene_id"])
    loc = state["locations"].get(state["current"])
    st.caption(" · ".join([_when(state["time"]), loc["name"] if loc else "Локация не выбрана",
                           scene["name"] if scene else "Сцена не выбрана"]))
    if data["combat_active"]:
        actor = engine.get_current_actor(data)
        st.write(f"Бой · Раунд {data['round']} · Ход: {actor['name'] if actor else 'ожидание'}")
    else:
        st.write("Вне боя")
    bindings = character_bindings(data)
    for token, char in bindings.items():
        actor = data["characters"][char]
        hp, cap = engine.hp_fields(actor)
        mana = f" · MP {actor['mana_current']}/{actor['mana_max']}" if "mana_max" in actor else ""
        st.text(f"{actor['name']} · HP {actor[hp]}/{actor[cap]}{mana} · Эффекты {len(actor.get('effects', []))}")
    statuses = data.get("scenario_progress", {}).get("quests", {})
    quests = [row["name"] for key, row in data.get("scenario", {}).get("quests", {}).items()
              if statuses.get(key) == "Активен"]
    if quests:
        st.text("Активные квесты · " + ", ".join(quests))
    drafts = catalog(data)["drafts"]
    pending = sum(row["status"] == "pending" for row in drafts.values())
    pending += sum(not row["recipient"] and not row["discarded"]
                   for batch in data.get("loot_batches", []) for row in batch["items"])
    if pending:
        st.caption(f"Добыча к распределению · {pending}")
    for row in reversed(state["chronicle"][-3:]):
        st.text(f"{_when(row['time'])} · {row['title']}")
    st.caption(("Есть несохранённые изменения" if dirty else "Состояние синхронизировано") + f" · {revision[:12]}")
    _links(key, campaign, [
        ("Бой и награды", "Бой", None), ("Листы отряда", "Отряд", None), ("Сценарий", "Сценарий", None),
        ("Карта", "Карты мира", None), ("Квесты", "Квесты мира", None), ("Летопись", "Летопись", None),
    ])


def _participants(data):
    return ui._labels({token: actor["name"] for token, actor in engine.participants(data)})


def _correction(data, token, key, revision, write):
    actor = engine.participant(data, token)
    bindings = character_bindings(data)
    fields = {name: gm.FIELDS[name] for name in ("hp", "initiative")}
    if "mana_max" in actor:
        fields["mana"] = gm.FIELDS["mana"]
    balances = actor.get(abilities.OWNER_STATE, {}).get("resources", {})
    if balances:
        fields["resource"] = gm.FIELDS["resource"]
    if token in bindings:
        from kalista_characters import HERO_ID

        if bindings[token] == HERO_ID or actor.get("sheet_profile"):
            fields["currency"] = gm.FIELDS["currency"]
        if not data["combat_active"]:
            fields["skill_points"] = gm.FIELDS["skill_points"]
            if "xp" in runtime._profile(actor):
                fields.update({name: gm.FIELDS[name] for name in ("xp", "level")})
    field = ui._pick("Корректируемый параметр", fields, key+"field")
    form = key+field+":"
    resource = None
    if field == "resource":
        defs = abilities._catalog(data)["resources"]
        resource = ui._pick("Ресурс участника", ui._names({ident: defs[ident] for ident in balances}), form+"resource")
        form += resource+":"
        current = balances[resource]["current"]
    elif field == "hp":
        current = actor[engine.hp_fields(actor)[0]]
    elif field == "mana":
        current = actor["mana_current"]
    elif field == "currency":
        from kalista_economy import coins, _purse

        current = coins(_purse(actor))
    elif field == "initiative":
        current = data["initiative_overrides"].get(token, actor.get("initiative", 10))
    else:
        current = (actor if field == "skill_points" else runtime._profile(actor))[field]
    value = _input("Новое значение", form+"value", current, 0)
    options = _participants(data)
    if field in {"xp", "level", "skill_points", "currency"}:
        options = {key: title for key, title in options.items() if key in bindings}
    extra = ui._many("Применить также к", {k: v for k, v in options.items() if k != token}, form+"others", [])
    reason = _text("Причина корректировки", form+"reason")
    _publish(form, "Записать корректировку", revision, write, "correct", [token, *extra], field, value,
             reason=reason, resource=resource)


def _game(data, token, key, revision, write):
    options = {"damage": "Нанести урон", "heal": "Лечение"}
    actor = engine.participant(data, token)
    if "mana_current" in actor:
        options["mana"] = "Восстановить ману"
    balances = actor.get(abilities.OWNER_STATE, {}).get("resources", {})
    if balances and token in character_bindings(data):
        options["resource"] = "Изменить игровой ресурс"
    operation = ui._pick("Игровое действие", options, key+"operation")
    form = key+operation+":"
    resource = None
    if operation == "resource":
        definitions = abilities._catalog(data)["resources"]
        resource = ui._pick("Игровой ресурс", ui._names({ident: definitions[ident] for ident in balances}), form+"resource")
        amount = _input("Изменение ресурса", form+"amount", 1)
    else:
        amount = _input("Величина действия", form+"amount", 1, 1)
    dtype = "Физический"
    if operation == "damage":
        dtype = ui._pick("Тип урона", {name: name for name in engine.DAMAGE_TYPES}, form+"damage")
    _publish(form, "Выполнить игровое действие", revision, write, "game", token, operation, amount,
             damage_type=dtype, resource=resource)


def _effects(data, token, key, revision, write):
    actor = engine.participant(data, token)
    rows = gm.effect_rows(data, actor)
    selected = _optional("Действующий эффект", {ref: " · ".join(filter(None, view)) for ref, view in rows.items()}, key+"effect")
    if selected:
        form = f"{key}{selected}:"
        reason = _text("Причина правки эффекта", form+"reason")
        source, ident = selected
        if source == "native":
            row = next(row for row in actor["effects"] if row["id"] == ident)
            duration = _input("Остаток длительности (0 — бессрочно)", form+"duration", row["duration"] or 0, 0)
            stacks = None
        else:
            row = actor[runtime.TIMED][ident]
            cap = row["duration"].get("count", 0)
            duration = _input("Остаток длительности", form+"duration", row["left"], 1, cap) if cap else None
            stacks = _input("Число стаков", form+"stacks", len(gm._stack_matches(actor, row)), 1)
        _publish(form, "Изменить эффект", revision, write, "effect", token, "modify", selector=selected,
                 reason=reason, duration=duration or None, stacks=stacks)
        _publish(form, "Снять выбранный эффект", revision, write, "effect", token, "remove", selector=selected, reason=reason)
    else:
        form = key+"new:"
        kind = ui._pick("Вид накладываемого эффекта", engine.EFFECT_KINDS, form+"kind")
        effect = dict(kind=kind, name=_text("Название эффекта", form+"name"),
                      value=_input("Величина эффекта", form+"value", 1),
                      element=ui._pick("Стихия эффекта", {key: key for key in engine.DAMAGE_TYPES}, form+"element", "Огонь"),
                      duration=_input("Длительность (0 — бессрочно)", form+"duration", 1, 0) or None)
        reason = _text("Причина наложения", form+"reason")
        _publish(form, "Наложить эффект", revision, write, "effect", token, "add", effect=effect, reason=reason)
    with st.expander("Перезарядки и заряды"):
        form = key+"recharge:"
        cooldown = _flag("Сбросить перезарядки", form+"cooldown", True)
        charges = _flag("Восстановить заряды", form+"charges", True)
        reason = _text("Причина восстановления", form+"reason")
        _publish(form, "Применить восстановление", revision, write, "recharge", token, cooldown=cooldown,
                 charges=charges, reason=reason)


def _character(data, campaign, key, revision, write):
    token = ui._pick("Участник панели", _participants(data), key+"token")
    actor = engine.participant(data, token)
    hp, cap = engine.hp_fields(actor)
    st.caption(f"{actor['name']} · HP {actor[hp]}/{actor[cap]}")
    modes = {"admin": "Административная корректировка", "game": "Игровое действие", "effects": "Эффекты и заряды",
             "links": "Инвентарь, навыки и связи"}
    mode = ui._pick("Режим работы", modes, key+"mode")
    path = f"{key}{token}:{mode}:"
    if mode == "admin":
        st.caption("Запись значения без автоматических реакций.")
        _correction(data, token, path, revision, write)
    elif mode == "game":
        st.caption("Штатная обработка урона, лечения и маны с реакциями.")
        _game(data, token, path, revision, write)
    elif mode == "effects":
        _effects(data, token, path, revision, write)
    else:
        character = character_bindings(data).get(token)
        if character:
            _social(data, character, path, revision, write)
        _links(path, campaign, [
            ("Листы и личный инвентарь", "Отряд", character), ("Назначения способностей", "Способности", character),
            ("Каталог и выдача предметов", "Предметы", None), ("Фракции и репутация", "Фракции и репутация", None),
            ("Состояние квестов", "Квесты мира", None),
        ])


def _social(data, character, key, revision, write):
    import kalista_economy as economy

    references = economy._targets(data)
    if target := _optional("Изменить репутацию с", references, key+"reputation"):
        form = f"{key}rep:{target}:"
        score = _input("Новое значение репутации", form+"value", economy.reputation(data, character, target))
        reason = _text("Причина изменения репутации", form+"reason")
        _publish(form, "Записать репутацию", revision, write, "social", character, "reputation",
                 target, score, reason=reason)
    factions = economy.component(data)["factions"]
    if faction := _optional("Изменить членство во фракции", ui._names(factions), key+"faction"):
        form = f"{key}faction:{faction}:"
        rank = ui._pick("Новое членство", {None: "Вне фракции", "": "Без звания",
                                          **{rank: rank for rank in factions[faction].get("ranks", [])}}, form+"rank")
        reason = _text("Причина изменения членства", form+"reason")
        _publish(form, "Записать членство", revision, write, "social", character, "membership",
                 faction, rank, reason=reason)


def _rewards(data, key, revision, write):
    choices = ui._labels({ident: row["name"] for ident, row in data["characters"].items()})
    recipients = ui._many("Получатели награды", choices, key+"recipients", [])
    reason = _text("Причина выдачи награды", key+"reason")
    reward = _reward(data, key+"values:", {})
    summary = gm.reward_summary(data, reward)
    if summary:
        st.caption("Предпросмотр награды")
        for row in summary:
            st.text(row)
    confirmed = _flag("Подтверждаю выдачу награды", key+"confirmed")
    _publish(key, "Выдать комплексную награду", revision, write, "grant", recipients, reward, reason=reason,
             disabled=not (confirmed and reward and recipients and summary) or data["combat_active"])


def _world(data, campaign, key, revision, write):
    st.caption(_when(world.model(data)["time"]))
    minutes = _input("Продвинуть время на минут", key+"minutes", 60, 1)
    _publish(key, "Продвинуть игровое время", revision, write, "world", "time", minutes, disabled=data["combat_active"])
    _links(key, campaign, [
        ("Локации", "Мир", "locations"), ("NPC", "Мир", "npcs"), ("Флаги мира", "Мир", "flags"),
        ("Полный календарь", "Мир", "time"), ("Видимость карт", "Карты мира", None),
        ("Прогресс квестов", "Квесты мира", None), ("Репутация и фракции", "Фракции и репутация", None),
        ("Торговцы", "Торговля", None), ("Летопись", "Летопись", None),
    ])


def _saves(data, key, revision, write, path):
    from kalista_storage import list_snapshots, undo_entries

    st.code(revision, language=None)
    st.download_button("Скачать экспорт кампании", json.dumps(data, ensure_ascii=False, indent=2),
                       "campaign.json", "application/json")
    _publish(key+"snapshot:", "Создать снимок", revision, write, "snapshot")
    with st.expander("Восстановление и отмена"):
        st.warning("Восстановление или отмена заменит текущее состояние кампании.")
        snapshots = {row.name: row.name for row in list_snapshots(path)}
        selected = _optional("Снимок для восстановления", snapshots, key+"recover:snapshot")
        confirmed = _flag("Подтверждаю замену состояния", key+"recover:confirmed")
        if selected:
            _publish(key+"recover:", "Восстановить снимок", revision, write, "restore", selected, confirmed=confirmed,
                     disabled=not confirmed)
        if path.with_suffix(".json.bak").is_file():
            _publish(key+"recover:", "Восстановить резервную копию", revision, write, "backup", confirmed=confirmed,
                     disabled=not confirmed)
        entries = undo_entries(path) if path.is_file() else []
        if entries:
            _publish(key+"recover:", "Отменить последнее изменение", revision, write, "undo", confirmed=confirmed,
                     disabled=not confirmed)


def render(data, identity, campaign, title, revision, write, path, dirty):
    gm._gm(identity)
    key = f"{ui.EDIT_PREFIX}gm:{campaign}:"
    st.header("Панель мастера")
    st.subheader(title)
    section = ui._pick("Раздел панели", {name: name for name in (
        "Сводка", "Участники", "Бой", "Мир", "Награды", "Журнал ведущего", "Сохранения")}, key+"section")
    form = key+section+":"
    if section == "Сводка":
        _summary(data, campaign, form, revision, dirty)
    elif section == "Участники":
        _character(data, campaign, form, revision, write)
    elif section == "Бой":
        st.caption("Инициативу и запасы участников можно корректировать в разделе «Участники».")
        _links(form, campaign, [
            ("Открыть управление боем", "Бой", None), ("Противники и подкрепления", "Противники", None),
            ("Столкновение сценария", "Сценарий", None),
        ])
    elif section == "Мир":
        _world(data, campaign, form, revision, write)
    elif section == "Награды":
        _rewards(data, form, revision, write)
    elif section == "Журнал ведущего":
        for row in data.get(gm.JOURNAL, []):
            with st.expander(f"{row['type']} · {_when(row['time'])} · {row['initiator']}"):
                st.text(", ".join(row["objects"]))
                for change in row["changes"]:
                    st.text(change)
                if row["reason"]:
                    st.text(row["reason"])
    else:
        _saves(data, form, revision, write, path)
