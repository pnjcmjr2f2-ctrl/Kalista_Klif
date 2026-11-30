"""Streamlit views for the shared GM library."""
from copy import deepcopy

import streamlit as st

import kalista_ability_ui as widgets
import kalista_items as items
import kalista_library as lib
from kalista_campaigns import campaign_catalog
from kalista_engine import DEFAULT, migrate_save
from kalista_rarity import RARITIES
from kalista_storage import read_state


def _tags(value):
    return sorted({word.strip() for word in value.split(",") if word.strip()})


def _metadata(prefix, suggested):
    name = st.text_input("Название записи", suggested.get("name", ""), key=prefix+"name")
    desc = st.text_area("Описание записи", suggested.get("description", ""), key=prefix+"desc")
    tags = st.text_input("Теги через запятую", ", ".join(suggested.get("tags", [])), key=prefix+"tags")
    category = st.text_input("Категория записи", suggested.get("category", ""), key=prefix+"category")
    notes = st.text_area("Заметки ведущего", suggested.get("notes", ""), key=prefix+"notes")
    return lambda: lib.metadata(name, desc, _tags(tags), category, notes)


def _selection(label, records, prefix):
    labels = widgets._labels({key: value["metadata"]["name"] for key, value in records.items()})
    return st.multiselect(label, list(labels), format_func=labels.__getitem__, key=prefix)


def _store(path, identity, revision, make_entries, *, replace=False):
    try:
        lib.update(path, identity, revision, make_entries(), replace=replace)
    except (ValueError, OSError) as exc:
        st.error(str(exc))
    else:
        st.session_state["_library_notice"] = "Библиотека сохранена"
        st.rerun()


def _capture(path, data, identity, revision, root):
    source = lib.catalogue(data, identity)
    choices = widgets._labels({key: f"{lib.KINDS[lib._split(key)[0]]} · {row['name']}" for key, row in source.items()})
    selected = st.multiselect("Определения текущей кампании", list(choices), format_func=choices.__getitem__, key=root+"keys")
    suggested = source[selected[0]] if len(selected) == 1 else {}
    suffix = "|".join(selected)
    with st.form(root+suffix+":"+revision):
        details = _metadata(root+suffix, suggested)
        if st.form_submit_button("Сохранить в библиотеку", disabled=not selected):
            _store(path, identity, revision, lambda: {None: lib.capture(data, identity, selected, details())})


def _filtered(entries, root):
    query = st.text_input("Поиск по названию", key=root+"query").casefold()
    kind = st.selectbox("Тип компонента", ["", *lib.KINDS], format_func=lambda key: lib.KINDS.get(key, "Все"),
                        key=root+"kind")
    tag = st.text_input("Фильтр по тегу", key=root+"tag").strip().casefold()
    category = st.text_input("Фильтр по категории записи", key=root+"category").strip().casefold()
    level = st.number_input("Уровень подбора (0 — любой)", 0, 1650, 0, key=root+"level")
    rarity = st.selectbox("Редкость", ["", *RARITIES], format_func=lambda key: key or "Любая", key=root+"rarity")
    archetype = st.text_input("Архетип", key=root+"arch").strip().casefold()

    def applies(pack):
        meta = pack["metadata"]
        if tag and tag not in {value.casefold() for value in meta["tags"]}:
            return False
        if category and category not in meta["category"].casefold():
            return False
        if query and query not in meta["name"].casefold() and not any(
                query in row["name"].casefold() for row in pack["nodes"].values()):
            return False
        for key, row in pack["nodes"].items():
            typ, _ = lib._split(key)
            if kind and kind != typ or rarity and row.get("rarity") != rarity:
                continue
            model = row.get("metadata", {})
            if archetype and archetype not in str(model.get("archetype", row.get("archetype", ""))).casefold():
                continue
            if level:
                minimum = model.get("min_level", row.get("min_level", row.get("level", 1)))
                maximum = model.get("max_level", row.get("level", 1650))
                if not minimum <= level <= maximum:
                    continue
            return True
        return False

    return {key: pack for key, pack in entries.items() if applies(pack)}


def _summary(pack):
    root = pack["metadata"]
    st.subheader(root["name"])
    if root["description"]:
        st.write(root["description"])
    if root["category"] or root["tags"]:
        st.caption(" · ".join(filter(None, [root["category"], *root["tags"]])))
    if root["notes"]:
        st.caption(root["notes"])
    labels = {key: row["name"] for key, row in pack["nodes"].items()}
    for key, refs in pack["dependencies"].items():
        kind, _ = lib._split(key)
        linked = " → " + ", ".join(labels[other] for other in refs) if refs else ""
        st.write(f"{lib.KINDS[kind]} · {labels[key]}{linked}")


def _scale(identity, pack, prefix):
    supported = {key: row["name"] for key, row in pack["nodes"].items()
                 if lib._split(key)[0] in {"ability", "resource", "item", "set", "character", "enemy"}}
    if not supported:
        return
    with st.expander("Сравнить масштабирование"):
        chosen = st.selectbox("Определение для предпросмотра", list(supported),
                              format_func=supported.__getitem__, key=prefix+"node")
        input_levels = st.text_input("Уровни через запятую", "1, 500, 1650", key=prefix+"levels")
        try:
            levels = list(dict.fromkeys(int(text.strip()) for text in input_levels.split(",") if text.strip()))
            if not 1 <= len(levels) <= 8:
                raise ValueError("Укажите от одного до восьми уровней")
            rows = lib.scaled_preview(identity, pack, chosen, levels)
            override = {}
            fields = {row["Параметр"]: row["База"] for row in rows if "База" in row}
            if fields and st.checkbox("Пример ручного переопределения", key=prefix+chosen+"change"):
                parameter = st.selectbox("Параметр для переопределения", list(fields), key=prefix+chosen+"parameter")
                override[parameter] = st.number_input("Новое значение", value=float(fields[parameter]),
                                                      key=prefix+chosen+parameter+"value")
                rows = lib.scaled_preview(identity, pack, chosen, levels, override)
        except (ValueError, TypeError, KeyError) as exc:
            st.warning(str(exc))
        else:
            if rows:
                st.table([{key: value for key, value in row.items() if key != "Масштабирование"} for row in rows])
                for row in rows:
                    if row.get("Масштабирование"):
                        st.write(row["Параметр"], row["Масштабирование"])
            else:
                st.caption("У этого определения нет числовых параметров масштабирования.")


def _install(selection, active, identity, pack, prefix, library_revision, pending, refresh):
    names = {None: "Исходная Калиста"}
    names.update({info.campaign_id: info.name for info in campaign_catalog(selection.root) if not info.archived})
    options = list(names)
    target = st.selectbox("Целевая кампания", options, index=options.index(active.campaign_id),
                          format_func=names.__getitem__, key=prefix+"destination")
    policies = {"cancel": "Остановиться при конфликте", "copy": "Установить независимые копии",
                "replace": "Явно заменить совместимые определения"}
    policy = st.selectbox("При конфликте ID", list(policies), format_func=policies.__getitem__, key=prefix+"policy")
    key = prefix+"plan"
    if st.button("Предпросмотр установки", key=prefix+"preview"):
        try:
            with selection.current(active):
                path = selection.save_path(target)
                previous, rev = read_state(path)
                mapping = lib.preview_changes(migrate_save(DEFAULT if previous is None else previous),
                                              identity, pack, policy)
            st.session_state[key] = (target, policy, pack, library_revision, rev, mapping)
        except (ValueError, OSError) as exc:
            st.session_state.pop(key, None)
            st.error(str(exc))
    draft = st.session_state.get(key)
    if draft is None or draft[:4] != (target, policy, pack, library_revision):
        return
    _, _, _, _, revision, mapping = draft
    names = {key: row["name"] for key, row in pack["nodes"].items()}
    st.caption(f"Компонентов с зависимостями · {len(mapping)}")
    decisions = {"new": "Новое определение", "copy": "Независимая копия",
                 "reuse": "Совпадает, используется существующее", "replace": "Замена"}
    for original, action in mapping.items():
        st.write(f"{names[original]} · {decisions[action]}")
    if policy == "replace":
        confirmed = st.checkbox("Подтверждаю замену конфликтующих определений", key=prefix+"replace:"+revision)
    else:
        confirmed = True
    if st.button("Установить в кампанию", disabled=not confirmed, key=prefix+"install:"+revision):
        try:
            if target == active.campaign_id and pending():
                raise ValueError("Сначала сохраните или отмените правки активной кампании")
            with selection.current(active):
                lib.install(selection.save_path(target), identity, revision, pack, policy)
            if target == active.campaign_id:
                refresh()
        except (ValueError, OSError) as exc:
            st.error(str(exc))
        else:
            st.session_state.pop(key, None)
            st.session_state["_library_notice"] = "Компоненты установлены"
            st.rerun()


def _edit_selected(path, identity, entries, selected, revision, root):
    if len(selected) == 1:
        ident = selected[0]
        pack = entries[ident]
        with st.form(root+"metadata:"+ident+revision):
            details = _metadata(root+"meta:"+ident+":", pack["metadata"])
            save = st.form_submit_button("Сохранить метаданные")
            copy = st.form_submit_button("Копировать запись или пакет")
            if save or copy:
                _store(path, identity, revision,
                       lambda: {(ident if save else None): {**pack, "metadata": details()}}, replace=save)
    with st.expander("Массовые правки"):
        add = st.text_input("Добавить теги", key=root+"add")
        remove = st.text_input("Удалить теги", key=root+"remove")
        use_category = st.checkbox("Назначить категорию всем выбранным", key=root+"use-cat")
        category = st.text_input("Новая категория", key=root+"cat") if use_category else None
        level = st.number_input("Уровень шаблонов (0 — без изменения)", 0, 1650, 0, key=root+"new-level")
        signature = (selected, revision, add, remove, category, level)
        preview_key = root+"batch"
        if st.button("Предпросмотр массовых правок", key=root+"batch-preview"):
            try:
                proposed = lib.revise_entries(identity, {key: entries[key] for key in selected},
                                              add_tags=_tags(add), remove_tags=_tags(remove), category=category,
                                              level=level or None)
            except (ValueError, OSError) as exc:
                st.error(str(exc))
                st.session_state.pop(preview_key, None)
            else:
                st.session_state[preview_key] = (signature, proposed)
        preview = st.session_state.get(preview_key)
        if preview and preview[0] == signature:
            proposed = preview[1]
            for key, pack in proposed.items():
                meta = pack["metadata"]
                st.write(meta["name"], meta["category"], meta["tags"])
                if level:
                    st.caption(f"Уровень совместимых шаблонов · {level}")
            if st.button("Подтвердить массовые правки", key=root+"batch-save:"+revision):
                _store(path, identity, revision, lambda: proposed, replace=True)


def render(path, data, identity, selection, active, pending, refresh):
    try:
        state, revision = lib.read(path, identity)
    except (ValueError, OSError) as exc:
        st.error(str(exc))
        return
    root = "library:"
    st.header("Библиотека")
    if note := st.session_state.pop("_library_notice", None):
        st.success(note)
    mode = st.radio("Раздел библиотеки", ["Записи", "Из кампании", "Импорт и восстановление"], horizontal=True)
    if mode == "Из кампании":
        _capture(path, data, identity, revision, root+str(active.campaign_id)+":capture:")
        return
    if mode == "Импорт и восстановление":
        upload = st.file_uploader("Пакет компонентов JSON", type=["json"])
        if upload is not None:
            try:
                pack = lib.import_json(identity, upload.getvalue())
            except (ValueError, OSError) as exc:
                st.error(str(exc))
            else:
                _summary(pack)
                if st.button("Сохранить импортированный пакет", key=root+"import:"+revision):
                    _store(path, identity, revision, lambda: {None: pack})
        confirmed = st.checkbox("Подтверждаю восстановление библиотеки из резервной копии")
        if st.button("Восстановить библиотеку", disabled=not confirmed, key=root+"restore:"+revision):
            try:
                lib.restore(path, identity, revision)
            except (ValueError, OSError) as exc:
                st.error(str(exc))
            else:
                st.rerun()
        return

    entries = _filtered(state["entries"], root+"filter:")
    selected = _selection("Записи для просмотра и установки", entries, root+"entries")
    if not selected:
        st.info("Выберите записи библиотеки.")
        return
    key = root+"selected:"+"|".join(selected)+":"
    _edit_selected(path, identity, entries, selected, revision, key)
    packs = [entries[ident] for ident in selected]
    try:
        pack = packs[0] if len(packs) == 1 else lib.combine(identity, packs, lib.metadata("Выбранные компоненты"))
        payload = lib.export_json(identity, pack)
    except (ValueError, OSError) as exc:
        st.error(str(exc))
        return
    _summary(pack)
    if len(packs) > 1:
        package_name = st.text_input("Название нового пакета", key=key+"package-name")
        if st.button("Сохранить выбранные записи как пакет", key=key+"package-save:"+revision):
            _store(path, identity, revision, lambda: {None: {**pack, "metadata": lib.metadata(package_name)}})
    st.download_button("Экспорт пакета JSON", data=payload, file_name="atlas-components.json", mime="application/json",
                       key=key+"export")
    _scale(identity, pack, key+"scale:")
    _install(selection, active, identity, pack, key, revision, pending, refresh)
