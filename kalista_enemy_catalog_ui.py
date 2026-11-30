"""GM catalogue and controls for extended enemies."""
from copy import deepcopy
from random import SystemRandom
from uuid import uuid4

import streamlit as st

import kalista_abilities as a
import kalista_ability_runtime as runtime
import kalista_ability_ui as ui
import kalista_enemy_drops as drops
import kalista_enemy_generation as generation
import kalista_enemy_templates as core
import kalista_engine as e
import kalista_item_loot as loot
import kalista_items as items
from kalista_item_ui import _text, describe_instance
from kalista_rarity import RARITIES

STATS = dict(hp_max="Максимум HP", armor="Броня", attack_damage="Атака", initiative="Инициатива",
             spell_power="Сила заклинаний", critical_chance="Шанс крита", mana_max="Максимум маны")
GROUPS = dict(stats="Характеристики и сопротивления", actions="Действия", properties="Особые свойства")
RULES = dict(standard="По редкости", custom="Индивидуальный процент", always="Гарантированно", never="Запрещено")
TRIGGERS = {**ui.TRIGGERS, "round_start": "Начало раунда"}
DIFFICULTY = {key: key for key in ("Обычный", "Элитный", "Босс")}


def _choices(values):
    return {value: value for value in values}


def _stats(root, old, scaling=None):
    selected = ui._many("Переопределяемые характеристики", STATS, root+"keys", old)
    result, rules = {}, {}
    for key in selected:
        result[key] = ui._input(st.number_input, STATS[key], value=float(old.get(key, int(key == "hp_max"))),
                                key=root+key)
        if scaling is not None:
            rule = ui._scaling(root+key+":growth:", scaling.get(key))
            if rule:
                rules[key] = rule
    return result, rules


def _resists(root, old):
    selected = ui._many("Заданные сопротивления и уязвимости", _choices(e.ELEMENTS), root+"elements", old)
    return {key: ui._input(st.number_input, key, -100., 95., value=float(old.get(key, 0)), key=root+key)
            for key in selected}


def _actions(rows, prefix):
    from kalista_player_ui import action_form

    key = prefix+"actions"
    actions = st.session_state.setdefault(key, deepcopy(rows))

    def save(values):
        st.session_state[key] = values
        st.rerun()

    for action in actions:
        with st.expander(action["name"]):
            action_form(None, action, actions, save_actions=save, key_prefix=prefix)
    with st.expander("Добавить обычное действие"):
        action_form(None, None, actions, save_actions=save, key_prefix=prefix)
    return actions


def _summon_fields(data, prefix, old, level):
    templates = ui._names(core.definitions(data))
    if not templates:
        st.caption("Сначала сохраните шаблон подкрепления.")
        return None
    ident = ui._pick("Шаблон подкрепления", templates, prefix+"template", old.get("template"))
    count = ui._count("Количество подкреплений", prefix+"count", old.get("count", 1), 1, core.MAX_SUMMONS)
    limit = ui._count("Лимит на призывателя", prefix+"limit", old.get("limit", core.MAX_SUMMONS), 1, core.MAX_SUMMONS)
    result = {"template": ident, "count": count, "limit": limit,
              "reward": ui._input(st.checkbox, "Начислять награду", value=old.get("reward", False), key=prefix+"reward")}
    if ui._input(st.checkbox, "Фиксировать уровень подкрепления", value="level" in old, key=prefix+"fixed"):
        result["level"] = ui._count("Уровень подкрепления", prefix+"level", old.get("level", level), 1, a.MAX_LEVEL)
    if ui._input(st.checkbox, "Фиксировать инициативу", value="initiative" in old, key=prefix+"init?"):
        result["initiative"] = ui._count("Инициатива подкрепления", prefix+"init", old.get("initiative", 0))
    if ui._input(st.checkbox, "Указать позиции", value="positions" in old, key=prefix+"positions?"):
        initial = old.get("positions", [])
        result["positions"] = [[ui._input(st.number_input, f"{axis} · {index+1}",
                                value=float(initial[index][column] if index < len(initial) else
                                            (index*5 if column == 0 else 10)),
                                key=f"{prefix}{index}:{axis}") for column, axis in enumerate(("X", "Y"))]
                               for index in range(count)]
    return result


def _phases(data, prefix, old, assigned, resources, level):
    definitions = items._abilities(data)
    abilities = ui._names(definitions["abilities"])
    resource_names = ui._names(definitions["resources"])
    names = list(old)
    count = ui._count("Количество фаз", prefix+"count", len(names), maximum=20)
    phase_keys = [names[index] if index < len(names) else f"phase-{index+1}" for index in range(count)]
    result = {}
    for index, phase in enumerate(phase_keys):
        row = old.get(phase, {})
        key = f"{prefix}{phase}:"
        with st.expander(f"Фаза {index+1}"):
            trigger = ui._pick("Событие перехода", {t: TRIGGERS[t] for t in sorted(core.TRIGGERS)}, key+"event",
                               row.get("trigger", "manual"))
            value = {"trigger": trigger}
            source = ui._pick("Исходная фаза", {"": "Любая", **{item: f"Фаза {n+1}" for n, item in enumerate(phase_keys)}},
                              key+"from", row.get("from", ""))
            if source:
                value["from"] = source
            limit = ui._count("Лимит срабатываний", key+"limit", row.get("limit", 1), 1, 8)
            if limit != 1:
                value["limit"] = limit
            conditions = ui._conditions(key+"conditions:", row.get("conditions"), abilities, resource_names)
            if conditions:
                value["conditions"] = conditions
            turns = ui._count("Минимум завершённых личных ходов", key+"turns", row.get("after_turns", 0))
            if turns:
                value["after_turns"] = turns
            if trigger == "death":
                actors = ui._labels({token: actor["name"] for token, actor in e.participants(data)})
                actor = ui._pick("Чья гибель", {"": "Любой участник", **actors}, key+"participant", row.get("participant", ""))
                if actor:
                    value["participant"] = actor
            value["stats"], _ = _stats(key+"stats:", row.get("stats", {}))
            value["resists"] = _resists(key+"resists:", row.get("resists", {}))
            allowed = {ident: abilities[ident] for ident in assigned}
            for field, label in (("enable", "Включить способности"), ("disable", "Отключить способности")):
                value[field] = ui._many(label, allowed, key+field, row.get(field, []))
            manual = {ident: name for ident, name in allowed.items() if definitions["abilities"][ident]["trigger"] == "manual"}
            effect = ui._pick("Применить способность при переходе", {"": "Без способности", **manual}, key+"effect",
                              row.get("effect_ability", ""))
            if effect:
                value["effect_ability"] = effect
            status = ui._pick("Снять статус", {"": "Без снятия", **_choices(sorted(e.EFFECT_KINDS))}, key+"status", row.get("remove_status", ""))
            if status:
                value["remove_status"] = status
            value["heal"] = ui._count("Восстановить HP", key+"heal", row.get("heal", 0))
            value["resources"] = {ident: ui._input(st.number_input, "Изменение · "+resource_names[ident],
                                  value=row.get("resources", {}).get(ident, 0), key=key+"res:"+ident)
                                  for ident in resources}
            value["resources"] = {ident: delta for ident, delta in value["resources"].items() if delta}
            value["tactics"] = _text("Тактика", key+"tactics", row.get("tactics", ""))
            if ui._input(st.checkbox, "Призвать подкрепление", value="summon" in row, key=key+"summon?"):
                summon = _summon_fields(data, key+"summon:", row.get("summon", {}), level)
                if summon:
                    value["summon"] = summon
            if ui._input(st.checkbox, "Заменить действия в этой фазе", value="actions" in row, key=key+"actions?"):
                value["actions"] = _actions(row.get("actions", []), key+"change:")
            result[phase] = value
    return result


def _editor(data, old, key):
    names = items._abilities(data)
    name = _text("Название противника", key+"name", old.get("name", ""))
    level = ui._count("Уровень противника", key+"level", old.get("level", 1), 1, a.MAX_LEVEL)
    difficulty = ui._pick("Сложность противника", DIFFICULTY, key+"difficulty", old.get("difficulty", "Обычный"))
    result = dict(name=name, level=level, difficulty=difficulty,
                  description=_text("Описание противника", key+"desc", old.get("description", ""), multiline=True))
    meta = deepcopy(old.get("metadata", {}))
    profile = ui._pick("Архетип шаблона", {"": "Без архетипа", **ui._names(generation.profiles(data))},
                      key+"arch", meta.get("archetype", ""))
    if profile:
        meta["archetype"] = profile
    else:
        meta.pop("archetype", None)
    if meta:
        result["metadata"] = meta
    with st.expander("Характеристики противника"):
        result["size"] = ui._pick("Размер", _choices(sorted(core.SIZES)), key+"size", old.get("size", "Обычный"))
        result["strength"] = ui._input(st.number_input, "Коэффициент силы", .5, 3.,
                                      value=float(old.get("strength", 1)), key=key+"strength")
        result["attack_type"] = ui._pick("Стихия атаки", _choices(e.DAMAGE_TYPES), key+"attack",
                                       old.get("attack_type", "Физический"))
        result["stats"], result["scaling"] = _stats(key+"stats:", old.get("stats", {}), old.get("scaling", {}))
        result["resists"] = _resists(key+"resists:", old.get("resists", {}))
    with st.expander("Способности, ресурсы и экипировка"):
        result["abilities"] = ui._many("Способности противника", ui._names(names["abilities"]), key+"abilities", old.get("abilities", []))
        result["resources"] = ui._many("Ресурсы противника", ui._names(names["resources"]), key+"resources", old.get("resources", []))
        result["equipment"] = ui._many("Экипировка и расходники противника", ui._names(items._catalog(data)["templates"]),
                                      key+"gear", old.get("equipment", []))
    with st.expander("Фазы боя"):
        result["phases"] = _phases(data, key+"phases:", old.get("phases", {}), result["abilities"],
                                   result["resources"], level)
    with st.expander("Награды противника"):
        tables = ui._names(loot.catalog(data)["tables"])
        table = ui._pick("Таблица добычи противника", {"": "По правилам кампании", **tables}, key+"loot", old.get("loot_table", ""))
        if table:
            result["loot_table"] = table
        if ui._input(st.checkbox, "Задать базовый опыт", value="xp" in old, key=key+"xp?"):
            result["xp"] = ui._count("Базовый опыт", key+"xp", old.get("xp", 0), maximum=10**12)
        result["currency"] = {field: value for field, label in (("gold", "Золото"), ("silver", "Серебро"), ("copper", "Медь"))
                              if (value := ui._count(label, key+field, old.get("currency", {}).get(field, 0)))}
    result["actions"] = _actions(old.get("actions", []), key)
    return result


def _preview(data, spec):
    candidate = dict(data)
    catalog = dict(data.get(core.KEY, {}))
    catalog["templates"] = dict(core.definitions(data), **{"preview-only": spec})
    candidate[core.KEY] = catalog
    core._definition(candidate, spec, core.definitions(data))
    from random import Random

    actor = core._build(candidate, "preview-only", None, rng=Random(0))
    columns = st.columns(4)
    for index, (field, label) in enumerate(STATS.items()):
        if field in actor:
            columns[index % 4].metric(label, actor[field])
    st.caption("Сопротивления · " + " · ".join(f"{key} {value}%" for key, value in actor["resists"].items()))
    st.write(f"Уровень {spec['level']} · {spec.get('difficulty', 'Обычный')}")
    profile = generation.profiles(data).get(spec.get("metadata", {}).get("archetype"))
    if profile:
        st.caption(profile["name"])
    available = items._abilities(data)
    for field, records, title in (("abilities", available["abilities"], "Способности"),
                                  ("resources", available["resources"], "Ресурсы"),
                                  ("equipment", items._catalog(data)["templates"], "Предметы")):
        if spec.get(field):
            st.caption(title + " · " + ", ".join(records[key]["name"] for key in spec[field]))
    if spec.get("actions"):
        st.caption("Действия · " + ", ".join(action["name"] for action in spec["actions"]))
    if spec.get("phases"):
        st.caption("Фазы · " + ", ".join(TRIGGERS[row["trigger"]] for row in spec["phases"].values()))
    if spec.get("loot_table"):
        st.caption("Таблица добычи · " + loot.catalog(data)["tables"][spec["loot_table"]]["name"])
    if "xp" in spec or spec.get("currency"):
        st.caption(f"Базовый опыт {spec.get('xp', 'по правилам')} · Монет {sum(spec.get('currency', {}).values())}")


def _generation(data, identity, root, revision, write):
    presets = generation.presets(data)
    preset = ui._pick("Сохранённый профиль генерации", {"": "Текущие параметры", **ui._names(presets)}, root+"preset")
    old = presets.get(preset, {})
    field = f"{root}fields:{preset}:"
    seen = ui._form_revision(field, revision)
    mode = ui._pick("Режим генерации", {"random": "Случайный", "semi": "Полуавтоматический"}, root+"mode")
    profiles = ui._names(generation.profiles(data))
    archetype = ui._pick("Архетип генерации", {"": "Случайный", **profiles}, field+"profile", old.get("archetype", ""))
    level = ui._count("Уровень генерации", field+"level", old.get("level", 1), 1, a.MAX_LEVEL)
    difficulty = ui._pick("Сложность генерации", DIFFICULTY, field+"difficulty", old.get("difficulty", "Обычный"))
    size = ui._count("Размер группы", field+"size", old.get("size", 1), 1, 24)
    budget = ui._input(st.number_input, "Бюджет силы", min_value=0., value=float(old.get("budget", 10)), key=field+"budget")
    abilities = ui._count("Максимум способностей", field+"max-abilities", old.get("max_abilities", 3), maximum=50)
    properties = ui._count("Максимум свойств", field+"max-properties", old.get("max_properties", 6), maximum=50)
    categories = ui._many("Допустимые категории предметов", _choices(sorted(items.CATEGORIES)), field+"categories",
                          old.get("categories", sorted(items.CATEGORIES)))
    with st.expander("Сохранить параметры генерации"):
        name = _text("Название профиля генерации", field+"name", old.get("name", ""))
        if ui._button("Сохранить профиль генерации", key=field+"save", disabled=data["combat_active"] or seen != revision):
            config = dict(name=name, level=level, difficulty=difficulty, size=size, budget=budget,
                          max_abilities=abilities, max_properties=properties, categories=categories)
            if archetype:
                config["archetype"] = archetype
            ui._commit(write, field, seen, generation.put_preset, config, ident=preset or None)
    draft = st.session_state.get(root+"draft")
    lock_options = {**GROUPS, "name": "Название", "level": "Уровень", "difficulty": "Сложность",
                    "metadata": "Архетип", **{f"stats.{key}": value for key, value in STATS.items()},
                    **{f"resists.{key}": "Сопротивление · "+key for key in e.ELEMENTS}}
    locks = ui._many("Закрепить параметры", lock_options, root+"locks") if mode == "semi" else []
    group = ui._pick("Группа переброса", {"": "Всё", **GROUPS}, root+"group") if draft and mode == "semi" else ""
    if ui._button("Перебросить" if draft else "Сгенерировать", key=root+"roll"):
        try:
            previous = draft["specs"] if draft else []
            rng = SystemRandom()
            pairs = [generation.generate(data, identity, level=level, difficulty=difficulty,
                     archetype=archetype or None, seed=rng.getrandbits(64), budget=budget, max_abilities=abilities,
                     max_properties=properties, categories=categories,
                     previous=previous[index] if mode == "semi" and index < len(previous) else None,
                     locked=locks, group=group or None) for index in range(size)]
        except ValueError as exc:
            st.error(str(exc))
        else:
            specs, powers = map(list, zip(*pairs))
            sequence = 1 + (draft["sequence"] if draft else 0)
            if draft:
                ui._clear(root+f"edit:{draft['sequence']}:")
            st.session_state[root+"draft"] = dict(specs=specs, powers=powers, sequence=sequence, revision=revision)
            st.rerun()
    if not draft:
        return
    index = ui._pick("Противник группы", {n: f"Противник {n+1}" for n in range(len(draft["specs"]))}, root+"index")
    edit = f"{root}edit:{draft['sequence']}:{index}:"
    st.caption(f"Стоимость сгенерированных свойств · {draft['powers'][index]:g}")
    record = _editor(data, draft["specs"][index], edit)
    with st.expander("Предпросмотр противника"):
        try:
            _preview(data, record)
        except (ValueError, KeyError) as exc:
            st.warning(str(exc))
    if ui._button("Применить правки к черновику", key=edit+"apply"):
        try:
            core._definition(data, record, core.definitions(data))
        except ValueError as exc:
            st.error(str(exc))
        else:
            draft["specs"][index] = deepcopy(record)
            st.rerun()
    outdated = draft["revision"] != revision
    if outdated:
        st.warning("Кампания изменилась. Обновите черновик перебросом перед записью.")
    if ui._button("Сохранить результат как шаблон", key=edit+"save", disabled=outdated or data["combat_active"]):
        ui._commit(write, root, draft["revision"], core.put_template, record)
    if ui._button("Добавить группу в бой", key=edit+"add", disabled=outdated):
        group_specs = list(draft["specs"])
        group_specs[index] = record
        ui._commit(write, root, draft["revision"], core.add_group, group_specs)


def _archive(data, root, revision, write):
    profiles = generation.profiles(data)
    source = ui._pick("Исходный профиль", ui._names(profiles), root+"profile")
    old = profiles[source]
    ident = ui._pick("Настраиваемый профиль", {"": "Новый", **ui._names(data.get(core.KEY, {}).get("archetypes", {}))},
                     root+"edit")
    if ident:
        old = profiles[ident]
    key = root+f"{source}:{ident}:"
    seen = ui._form_revision(key, revision)
    name = _text("Название архетипа", key+"name", old["name"] if ident else old["name"]+" (вариант)")
    factors = {stat: ui._input(st.number_input, STATS[stat], .5, 1.5, value=float(old["factors"].get(stat, 1)),
                               key=key+stat) for stat in generation.STATS}
    action = _text("Типичное действие", key+"action", old["action"])
    damage = ui._pick("Урон типичного действия", _choices(e.DAMAGE_TYPES), key+"damage", old["damage"])
    reach = ui._pick("Дальность типичного действия", _choices(("Ближняя", "Дальняя", "Любая")), key+"reach", old["reach"])
    tags = _text("Тематические теги через запятую", key+"tags", ", ".join(old["tags"]))
    abilities = ui._many("Предпочтительные способности", ui._names(items._abilities(data)["abilities"]), key+"abilities",
                         old.get("abilities", []))
    equipment = ui._many("Предпочтительная экипировка", ui._names(items._catalog(data)["templates"]), key+"equipment",
                         old.get("equipment", []))
    resists = _resists(key+"resists:", old.get("resists", {}))
    if ui._button("Сохранить архетип", key=key+"save", disabled=seen != revision or data["combat_active"]):
        ui._commit(write, key, seen, core.put_archetype, ident or uuid4().hex, dict(name=name, factors=factors,
                   action=action, damage=damage, reach=reach, tags=[tag.strip() for tag in tags.split(",") if tag.strip()],
                   abilities=abilities, equipment=equipment, resists=resists))


def _drop_settings(data, root, revision, write):
    config = drops.settings(data)
    seen = ui._form_revision(root, revision)
    chances = {key: ui._input(st.number_input, f"{key} · шанс, %", 0., 100.,
                              value=float(config["chances"][key]), key=root+key) for key in RARITIES}
    factor = ui._input(st.number_input, "Коэффициент за степень улучшения", 0., 1.,
                      value=float(config["improvement_factor"]), key=root+"factor")
    luck = ui._input(st.number_input, "Множитель удачи", 0., 100., value=float(config["luck"]), key=root+"luck")
    if ui._button("Сохранить вероятности", key=root+"save", disabled=seen != revision or data["combat_active"]):
        ui._commit(write, root, seen, drops.put_settings, dict(chances=chances, improvement_factor=factor, luck=luck))


def _target(data, definition, key):
    selected = any(set([effect["target"]] if "target" in effect else definition["targets"]) & {"target", "selected"}
                   for effect in definition["effects"])
    if selected or ui._condition_uses_target(definition["conditions"]):
        actors = {token: e.participant_label(data, token) for token, _ in e.participants(data)}
        return ui._pick("Цель способности", {None: "Выберите цель", **actors}, key)
    return None


def render_actor(data, token, identity, root, revision, write):
    a._gm(identity)
    actor = e.participant(data, token)
    if core.INSTANCE not in actor:
        return
    state = actor[core.INSTANCE]
    component = items._abilities(data)
    names, resource_names = ui._names(component["abilities"]), ui._names(component["resources"])
    root = f"{root}{token}:{revision}:"
    st.subheader(actor["name"])
    st.caption("Фаза · " + (state["current"] or "начальная"))
    if actor.get("tactics"):
        st.caption(actor["tactics"])
    with st.expander("Состояние, фазы и подкрепления"):
        for effect in actor["effects"]:
            st.write(effect["name"] + " · " + e.effect_lifetime(effect))
        for key, phase in state["phases"].items():
            st.write(f"{key} · {TRIGGERS[phase['trigger']]} · {state['uses'].get(key, 0)}/{phase.get('limit', 1)}")
            st.caption(ui._condition_text(phase.get("conditions"), names, resource_names))
            if phase.get("from"):
                st.caption("Предыдущая фаза · "+phase["from"])
            if phase.get("after_turns"):
                st.caption(f"Личных ходов · {state['turns']}/{phase['after_turns']}")
            if phase["trigger"] == "manual" and data["combat_active"]:
                available = (state["uses"].get(key, 0) < phase.get("limit", 1) and
                             phase.get("from", state["current"]) == state["current"] and actor["hp"] > 0 and
                             state["turns"] >= phase.get("after_turns", 0) and runtime._condition(
                                 data, phase.get("conditions"), token, dict(trigger="manual", source=token, target=token)))
                if ui._button("Запустить фазу · "+key, key=root+"phase:"+key, disabled=not available):
                    ui._commit(write, root, revision, core.switch_phase, token, key)
        if data["combat_active"] and not state["summoned"] and actor["hp"] > 0:
            spec = _summon_fields(data, root+"summon:", {}, actor["level"])
            if spec and ui._button("Вызвать подкрепление", key=root+"reinforce"):
                ui._commit(write, root, revision, core.summon, token, spec)

    for ident, record in actor[a.OWNER_STATE]["resources"].items():
        if runtime._balance(data, actor, ident) is not None:
            cap = a.effective_resource_maximum(component["resources"][ident], record, actor["level"], actor, ident)
            st.write(f"{resource_names[ident]} · {record['current']}/{cap}")
    for source, ident, entry in runtime._sources(data, actor):
        record = component["abilities"][ident]
        key = root+"ability:"+ident+":"
        with st.expander(names[ident]):
            ui._summary(record, names, resource_names, level=actor["level"], overrides=entry["overrides"])
            ui._state_line(record, entry)
            if record["trigger"] == "manual":
                target = _target(data, record, key+"target")
                try:
                    runtime._activation(data, identity, None, ident, target, enemy_token=token)
                except ValueError as exc:
                    st.caption(str(exc))
                else:
                    if ui._button("Активировать · "+names[ident], key=key+"cast"):
                        ui._commit(write, root, revision, core.activate, token, ident, target=target)
    for group, rows in actor[core.GEAR].items():
        for item in rows:
            key = root+"gear:"+item["id"]+":"
            with st.expander(item["name"]):
                describe_instance(data, item, actor["level"])
                if group == "equipment":
                    chance = drops.chance(data, item) if item["equipped"] and state["rewarded"] else 0
                    st.caption(f"Итоговый шанс выпадения · {chance:g}%")
                    if not state["rewarded"]:
                        st.caption("Награды отключены для этого противника.")
                    if not data["combat_active"]:
                        seen = ui._form_revision(key, revision)
                        rule = item.get("drop_rule", {})
                        mode = ui._pick("Правило выпадения", RULES, key+"mode", rule.get("mode", "standard"))
                        improvement = ui._count("Степень улучшения", key+"improvement", rule.get("improvement", 0), maximum=100)
                        proposed = {"mode": mode, "improvement": improvement}
                        if mode == "custom":
                            proposed["percent"] = ui._input(st.number_input, "Индивидуальный шанс, %", 0., 100.,
                                                           value=float(rule.get("percent", 0)), key=key+"percent")
                        if ui._button("Сохранить правило выпадения", key=key+"save", disabled=seen != revision):
                            ui._commit(write, key, seen, drops.configure, token, item["id"], proposed)
                else:
                    ident = item[items.INSTANCE]["snapshot"]["use_ability"]
                    st.caption(f"Количество · {item['qty']}")
                    if ident:
                        target = _target(data, component["abilities"][ident], key+"target")
                        try:
                            items._check_target(data, target)
                            items._usable_item_for(actor, item["id"])
                            runtime._activation(data, identity, None, ident, target, item=item, enemy_token=token)
                        except ValueError as exc:
                            st.caption(str(exc))
                        else:
                            if ui._button("Применить расходник · "+item["name"], key=key+"use"):
                                ui._commit(write, root, revision, core.activate, token, ident,
                                           target=target, item_id=item["id"])


def render(data, identity, campaign, revision, write):
    templates = core.list_templates(data, identity)
    root = f"{ui.EDIT_PREFIX}enemies:{campaign}:"
    st.header("Противники")
    section = ui._pick("Раздел противников", {"manual": "Шаблоны", "generation": "Генерация",
                      "archetypes": "Архетипы", "battle": "Противники на поле", "drops": "Выпадение экипировки"}, root+"section")
    if section == "generation":
        _generation(data, identity, root+"generation:", revision, write)
    elif section == "archetypes":
        _archive(data, root+"archetypes:", revision, write)
    elif section == "drops":
        _drop_settings(data, root+"drops:", revision, write)
    elif section == "battle":
        actors = {token: e.participant_label(data, token) for token, actor in e.participants(data) if core.INSTANCE in actor}
        if actors:
            token = ui._pick("Противник на поле", actors, root+"actor")
            render_actor(data, token, identity, root+"battle:", revision, write)
        else:
            st.info("Добавьте расширенного противника на поле.")
    else:
        labels = ui._names(templates)
        redirect = st.session_state.pop(root+"show", None)
        if redirect:
            st.session_state.pop(root+"template", None)
            ui._values()[root+"template"] = redirect
        ident = ui._pick("Шаблон каталога", {"": "Новый", **labels}, root+"template")
        key = f"{root}manual:{ident}:"
        seen = ui._form_revision(key, revision)
        spec = _editor(data, templates.get(ident, {}), key)
        with st.expander("Предпросмотр противника"):
            if spec["name"].strip():
                try:
                    _preview(data, spec)
                except (ValueError, KeyError) as exc:
                    st.warning(str(exc))
        if ui._button("Сохранить шаблон противника", key=key+"save", disabled=seen != revision or data["combat_active"]):
            ui._commit(write, key, seen, core.put_template, spec, template_id=ident or None, update=bool(ident), result=root+"show")
        if ident:
            copied = _text("Название копии", key+"copy-name", templates[ident]["name"]+" (копия)")
            if ui._button("Копировать шаблон противника", key=key+"copy", disabled=seen != revision or data["combat_active"]):
                ui._commit(write, key, seen, core.copy_template, ident, copied, result=root+"show")
            if ui._button("Добавить противника в бой", key=key+"spawn", disabled=seen != revision):
                ui._commit(write, key, seen, core.add_enemy, ident, level=spec["level"])
