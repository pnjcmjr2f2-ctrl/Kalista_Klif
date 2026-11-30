"""Optional campaign world overlays and extensions to the scenario quest journal."""
import base64
from copy import deepcopy
from io import BytesIO
from uuid import uuid4

from PIL import Image, ImageDraw, UnidentifiedImageError

import kalista_abilities as a
import kalista_economy as eco
import kalista_engine as e
import kalista_items as items
from kalista_auth import Identity
from kalista_characters import character_bindings
from kalista_map import ensure_positions, point
from kalista_storage import StaleState, read_state, write_state

KEY = "world"
MAX_IMAGE = 2 * 1024 * 1024
MAX_PIXELS = 4096**2
LOCATION_TYPES = ("Государство", "Регион", "Поселение", "Локация", "Подземелье", "Территория")
KINDS = ("Точка интереса", "Вход", "Выход", "Переход", "Подпись", "Зона", "Преграда", "NPC")
VISIBILITY = ("public", "hidden", "discovered", "gm")
EVENTS = ("quest", "scenario", "victory", "membership", "flag")
SUCCESS, FAILURE = "Выполнен", "Провален"


def model(data):
    return data.get(KEY, dict(version=1, time=0, locations={}, current="", maps={}, objects={},
                              npcs={}, quests={}, flags={}, routes={}, chronicle=[], auto={}, opened=[]))


def _edit(data):
    return data.setdefault(KEY, model(data))


def _outside(data):
    if data["schema_version"] != 34 or data["combat_active"]:
        raise ValueError("Изменение мира доступно вне боя в схеме 34")


def _scalar(value):
    if type(value) is bool:
        return
    if isinstance(value, str):
        a._text(value, "Значение флага")
    else:
        a._number(value, "Значение флага")


def _conditions(data, record):
    a._object(record, (), "Условия мира", {"flags", "reputation", "scene"})
    a._object(record.get("flags", {}), (), "Флаги условия", model(data)["flags"])
    for flag in record.get("flags", {}).values():
        _scalar(flag)
    if "reputation" in record:
        eco._gate(data, record["reputation"])
    if "scene" in record:
        a._reference(record["scene"], _scenario(data).get("scenes", {}), "Открываемая сцена")


def allows(data, character, condition):
    flags = model(data)["flags"]
    condition = condition or {}
    return (not condition.get("scene") or condition["scene"] in model(data)["opened"]) and all(key in flags and type(flags[key]) is type(value) and flags[key] == value
               for key, value in condition.get("flags", {}).items()) and eco.allows(data, character, condition.get("reputation"))


def _scenario(data):
    return data.get("scenario", {})


def _card_maps(data):
    from kalista_map_background import map_records

    return {key: row["name"] for key, row in map_records().items()} | {key: row["name"] for key, row in model(data)["maps"].items()}


def _location(data, row):
    state = model(data)
    a._object(row, {"name", "kind"}, "Локация", {"description", "parent", "region", "maps", "npcs", "merchants",
              "factions", "quests", "notes", "public", "condition"})
    a._text(row["name"], "Название локации", required=True)
    a._choice(row["kind"], LOCATION_TYPES, "Тип локации")
    for field in ("description", "notes"):
        a._text(row.get(field, ""), field)
    a._boolean(row.get("public", False), "Локация открыта")
    records = eco.component(data)
    if row.get("parent"):
        a._reference(row["parent"], state["locations"], "Родительская локация")
    if row.get("region"):
        a._reference(row["region"], records["regions"], "Регион экономики")
    for field, keys in (("maps", _card_maps(data)), ("npcs", {row["id"] for row in data["npcs"]}),
                        ("merchants", records["merchants"]), ("factions", records["factions"]),
                        ("quests", _scenario(data).get("quests", {}))):
        items._refs(row.get(field, []), keys, field)
    if "condition" in row:
        _conditions(data, row["condition"])


def _image(payload):
    if not isinstance(payload, bytes) or len(payload) > MAX_IMAGE:
        raise ValueError("Изображение должно занимать до 2 МиБ")
    try:
        with Image.open(BytesIO(payload), formats=("PNG", "JPEG", "WEBP")) as image:
            if image.width < 2 or image.height < 2 or max(image.size) > 4096 or image.width*image.height > MAX_PIXELS:
                raise ValueError("Размер карты от 2 до 4096 пикселей по каждой стороне")
            return image.convert("RGB")
    except (UnidentifiedImageError, Image.DecompressionBombError, OSError) as exc:
        raise ValueError("Нужно изображение PNG, JPEG или WebP") from exc


def _webp(image):
    buffer = BytesIO()
    image.save(buffer, format="WEBP", lossless=True)
    return buffer.getvalue()


def save_map(data, identity, name, *, ident=None, payload=None, ratio=1., public=False):
    from kalista_map_background import calibration, ensure_backgrounds

    a._gm(identity)
    _outside(data)
    a._text(name, "Название карты", required=True)
    a._number(ratio, "Метры на пиксель", .0001, 50)
    a._boolean(public, "Видимость карты")
    candidate = deepcopy(data)
    cards = _edit(candidate)["maps"]
    if ident is None:
        ident = uuid4().hex
    else:
        a._id(ident, "ID карты")
    if payload is None and ident not in cards:
        raise ValueError("Загрузите фон карты")
    row = deepcopy(cards.get(ident, {}))
    if payload is not None:
        image = _image(payload)
        content = _webp(image)
        if len(content) > MAX_IMAGE:
            raise ValueError("Сжатая карта превышает 2 МиБ")
        row.update(image=base64.b64encode(content).decode("ascii"), width=image.width, height=image.height)
    row.update(name=name, public=public)
    cards[ident] = row
    ensure_backgrounds(candidate)
    candidate["battle_maps"]["calibrations"][ident] = calibration([0, 0], [2, 0], ratio*2, row["width"], row["height"])
    candidate["map_revision"] = candidate.get("map_revision", 0)+1
    e.invalidate_player_requests(candidate, "Фон или масштаб карты изменились")
    items._publish(data, candidate)
    return ident


def map_visibility(data, identity, ident, public):
    a._gm(identity)
    a._reference(ident, _card_maps(data), "Карта")
    a._boolean(public, "Видимость карты")
    candidate = deepcopy(data)
    cards = _edit(candidate)["maps"]
    cards.setdefault(ident, {"name": _card_maps(candidate)[ident]})["public"] = public
    candidate["map_revision"] = candidate.get("map_revision", 0)+1
    items._publish(data, candidate)


def _object(data, row):
    a._object(row, {"name", "kind", "position", "visibility"}, "Объект карты",
              {"second", "description", "npc", "location", "movement", "attacks"})
    a._text(row["name"], "Имя объекта", required=True)
    a._text(row.get("description", ""), "Описание объекта")
    a._choice(row["kind"], KINDS, "Тип объекта")
    a._choice(row["visibility"], VISIBILITY, "Видимость объекта")
    point(row["position"])
    if row["kind"] in {"Преграда", "Зона"}:
        endpoint = point(row.get("second"))
        if endpoint == row["position"] or row["kind"] == "Зона" and any(
                coordinate == end for coordinate, end in zip(row["position"], endpoint)):
            raise ValueError("Координаты объекта должны образовывать отрезок или область")
    elif "second" in row:
        raise ValueError("Вторая точка допустима для зоны или преграды")
    if "npc" in row:
        a._reference(row["npc"], {npc["id"] for npc in data["npcs"]}, "NPC объекта")
    if "location" in row:
        a._reference(row["location"], model(data)["locations"], "Локация перехода")
    for key in ("movement", "attacks"):
        a._boolean(row.get(key, True), "Преграда")


def put_object(data, identity, card, record, ident=None):
    a._gm(identity)
    _outside(data)
    a._reference(card, _card_maps(data), "Карта")
    ident = ident or uuid4().hex
    a._id(ident, "ID объекта карты")
    candidate = deepcopy(data)
    records = _edit(candidate)["objects"].setdefault(card, {})
    records[ident] = deepcopy(record)
    _update_walls(candidate, card, ident)
    items._publish(data, candidate)
    return ident


def _update_walls(data, card, ident):
    row = model(data)["objects"][card].get(ident, {})
    walls = data["battle_maps"].setdefault("obstacles", {}).setdefault("map:"+card, [])
    key = "world:"+ident
    walls[:] = [wall for wall in walls if wall["id"] != key]
    if row.get("kind") == "Преграда":
        walls.append(dict(id=key, name=row["name"], first=point(row["position"]), second=point(row["second"]),
                          movement=row.get("movement", True), attacks=row.get("attacks", True)))
    data["map_revision"] = data.get("map_revision", 0)+1
    e.invalidate_player_requests(data, "Карта изменилась")


def delete_object(data, identity, card, ident):
    a._gm(identity)
    _outside(data)
    candidate = deepcopy(data)
    records = model(candidate)["objects"].get(card, {})
    a._reference(ident, records, "Объект карты")
    del records[ident]
    _update_walls(candidate, card, ident)
    items._publish(data, candidate)


def _zones(data, card):
    return [row for row in model(data)["objects"].get(card, {}).values()
            if row["kind"] == "Зона" and row["visibility"] in {"hidden", "gm"}]


def _overlap(first, second, zone):
    return all(max(min(left, right), min(top, bottom)) <= min(max(left, right), max(top, bottom))
               for left, right, top, bottom in zip(first, second, zone["position"], zone["second"]))


def visible_objects(data, card, public=False, character=None):
    zones = _zones(data, card) if public else ()
    if public and not map_open(data, card):
        return []
    return [dict(name=row["name"], kind=row["kind"], position=row["position"],
                 **({"second": row["second"]} if "second" in row else {}),
                 description=row.get("description", ""))
            for row in model(data)["objects"].get(card, {}).values()
            if not public or row["visibility"] in {"public", "discovered"}
            and not any(_overlap(row["position"], row.get("second", row["position"]), zone) for zone in zones)
            and (not row.get("npc") or npc_public(data, row["npc"], character))
            and (not row.get("location") or location_public(data, row["location"], character))]


def map_open(data, card):
    from kalista_map_background import map_records

    if card and map_records().get(card, {}).get("unavailable") and "image" not in model(data)["maps"].get(card, {}):
        return False
    return not card or model(data)["maps"].get(card, {}).get("public", True)


def public_walls(data, card, walls):
    if not map_open(data, card):
        return []
    records = model(data)["objects"].get(card, {})
    zones = _zones(data, card)
    return [wall for wall in walls if
            records.get(wall["id"].removeprefix("world:"), {}).get("visibility", "public") in {"public", "discovered"}
            and not any(_overlap(wall["first"], wall["second"], zone) for zone in zones)]


def redact_background(data, card, backdrop):
    """Redact pixels on the server, without shipping the hidden image or mask."""
    if not map_open(data, card):
        return None
    zones = _zones(data, card)
    if not zones or not backdrop:
        return backdrop
    from kalista_map_background import ROOT, catalog

    row = model(data)["maps"].get(card, {})
    if "image" in row:
        image = _image(base64.b64decode(row["image"], validate=True))
    else:
        asset = next(item for item in catalog() if item["id"] == card)
        with Image.open(ROOT / asset["file"]) as source:
            image = source.convert("RGB")
    ratio = data["battle_maps"]["calibrations"].get(card, {}).get("metres_per_pixel", 1.)
    draw = ImageDraw.Draw(image)
    for zone in zones:
        start, end = zone["position"], zone["second"]
        x = sorted(int(value/ratio) for value in (start[0], end[0]))
        y = sorted(int(-value/ratio) for value in (start[1], end[1]))
        draw.rectangle((x[0], y[0], x[1], y[1]), fill="#24212b")
    return {**backdrop, "id": f"{card}:public:{data.get('map_revision', 0)}",
            "src": "data:image/webp;base64,"+base64.b64encode(_webp(image)).decode("ascii")}


def _npc_meta(data, row):
    a._object(row, (), "Данные NPC мира", {"location", "faction", "quests", "merchants", "status", "public", "enemy"})
    state = eco.component(data)
    for key, records in (("location", model(data)["locations"]), ("faction", state["factions"]),
                         ("enemy", data.get("enemy_templates", {}).get("templates", {}))):
        if row.get(key):
            a._reference(row[key], records, key)
    items._refs(row.get("quests", []), _scenario(data).get("quests", {}), "Квесты NPC")
    items._refs(row.get("merchants", []), state["merchants"], "Торговцы NPC")
    a._text(row.get("status", ""), "Состояние NPC")
    a._boolean(row.get("public", False), "NPC известен")


def location_public(data, ident, character=None):
    location = model(data)["locations"][ident]
    return location.get("public", False) and allows(data, character, location.get("condition"))


def npc_public(data, ident, character=None):
    row = model(data)["npcs"].get(ident)
    if row is None:
        return True
    location = model(data)["locations"].get(row.get("location"))
    return row.get("public", False) and (location is None or location.get("public", False)
                                          and allows(data, character, location.get("condition")))


def put_npc(data, identity, record, meta, *, ident=None, copy_from=None):
    from kalista_scenarios import put_npc as scenario_npc, revise_scenario

    a._gm(identity)
    _outside(data)
    candidate = deepcopy(data)
    a._object(record, {"name"}, "NPC мира", {"role", "description", "public_notes", "gm_notes", "location", "side",
                                           "character_id", "biography"})
    a._text(record["name"], "Имя NPC", required=True)
    source = e.npc_record(candidate, copy_from or ident) if copy_from or ident else None
    if (copy_from or ident) and source is None:
        raise ValueError("NPC не найден")
    npc = deepcopy(source) if source else e.create_npc({"npcs": []}, record["name"])
    npc.update(record)
    if npc.get("character_id"):
        a._reference(npc["character_id"], candidate["characters"], "Лист NPC")
    npc["id"] = ident or uuid4().hex
    if "scenario" in candidate:
        definition = deepcopy(candidate["scenario"])
        fields = {key: value for key, value in npc.items() if key not in {"name", "id"}}
        scenario_npc(definition, identity, npc["id"], npc["name"], update=bool(ident), **fields)
        revise_scenario(candidate, identity, definition)
    else:
        if ident:
            candidate["npcs"][candidate["npcs"].index(source)] = npc
        else:
            candidate["npcs"].append(npc)
    _edit(candidate)["npcs"][npc["id"]] = deepcopy(meta)
    items._publish(data, candidate)
    return npc["id"]


def place_actors(data, identity, positions):
    a._gm(identity)
    _outside(data)
    candidate = deepcopy(data)
    for token, value in positions.items():
        e.participant(candidate, token)
        candidate["positions"][token] = point(value)
    ensure_positions(candidate)
    from kalista_map_background import remember_layout

    remember_layout(candidate)
    candidate["map_revision"] = candidate.get("map_revision", 0)+1
    e.invalidate_player_requests(candidate, "Расстановка изменена")
    items._publish(data, candidate)


def select_location(data, identity, ident, *, card=None, character=None, override=False):
    from kalista_map_background import assign_map, scene_key

    a._gm(identity)
    _outside(data)
    locations = model(data)["locations"]
    a._reference(ident, locations, "Локация")
    if not override and not allows(data, character, locations[ident].get("condition")):
        raise ValueError("Условия доступа к локации не выполнены")
    candidate = deepcopy(data)
    candidate[KEY]["current"] = ident
    if card is not None:
        a._reference(card, locations[ident].get("maps", []), "Карта локации")
        assign_map(candidate, card)
        candidate["battle_maps"].setdefault("scene_displays", {})[scene_key(candidate)] = card
        candidate["distance_mode"] = "meters"
        e.validate_action_state(candidate)
    items._publish(data, candidate)


def _reward(data, row):
    a._object(row, (), "Последствия квеста", {"xp", "currency", "items", "loot", "abilities", "resources",
                                             "reputation", "memberships", "flags", "locations", "scenes"})
    a._integer(row.get("xp", 0), "Опыт")
    a._integer(row.get("currency", 0), "Монеты в меди")
    catalog = items._catalog(data)["templates"]
    a._object(row.get("items", {}), (), "Награды предметами", catalog)
    for value in row.get("items", {}).values():
        a._integer(value, "Количество предметов", 1, 100)
    from kalista_item_loot import catalog as loot_catalog

    items._refs(row.get("loot", []), loot_catalog(data)["tables"], "Таблицы добычи")
    for field in ("abilities", "resources"):
        items._refs(row.get(field, []), items._abilities(data)[field], field)
    a._object(row.get("reputation", {}), (), "Изменения репутации", eco._targets(data))
    for value in row.get("reputation", {}).values():
        a._integer(value, "Изменение репутации", -eco.MAX_MONEY, eco.MAX_MONEY)
    factions = eco.component(data)["factions"]
    a._object(row.get("memberships", {}), (), "Членство в награде", factions)
    for key, value in row.get("memberships", {}).items():
        if value not in (None, "") and value not in factions[key].get("ranks", []):
            raise ValueError("Неизвестное звание награды")
    a._object(row.get("flags", {}), (), "Изменения флагов", model(data)["flags"])
    for value in row.get("flags", {}).values():
        _scalar(value)
    items._refs(row.get("locations", []), model(data)["locations"], "Открываемые локации")
    items._refs(row.get("scenes", []), _scenario(data).get("scenes", {}), "Открываемые сцены")


def _quest(data, row):
    a._object(row, {"kind", "stages", "outcomes"}, "Настройки квеста",
              {"character", "open", "complete", "limit"})
    a._choice(row["kind"], {"main", "side"}, "Вид задания")
    if "character" in row:
        a._reference(row["character"], data["characters"], "Владелец задания")
    a._integer(row.get("limit", 1), "Максимум прохождений", 1, 100)
    for field in ("open", "complete"):
        if field in row:
            _conditions(data, row[field])
    stages = a._mapping(row["stages"], "Этапы")
    goals = set()
    for ident, stage in stages.items():
        a._object(stage, {"name", "goals"}, "Этап", {"after"})
        a._text(stage["name"], "Название этапа", required=True)
        items._refs(stage.get("after", []), stages, "Предыдущие этапы")
        for key, goal in a._mapping(stage["goals"], "Цели").items():
            if key in goals:
                raise ValueError("Повторяется ID цели")
            goals.add(key)
            a._object(goal, {"name"}, "Цель", {"optional", "public"})
            a._text(goal["name"], "Описание цели", required=True)
            for field in ("optional", "public"):
                a._boolean(goal.get(field, field == "public"), field)
    _acyclic(stages, lambda row: row.get("after", ()), "Цикл этапов")
    outcomes = a._mapping(row["outcomes"], "Исходы")
    if not outcomes:
        raise ValueError("Нужен хотя бы один исход")
    for outcome in outcomes.values():
        a._object(outcome, {"name", "status"}, "Исход", {"condition", "reward"})
        a._text(outcome["name"], "Название исхода", required=True)
        a._choice(outcome["status"], {SUCCESS, FAILURE}, "Статус исхода")
        if "condition" in outcome:
            _conditions(data, outcome["condition"])
        _reward(data, outcome.get("reward", {}))


def _acyclic(records, edges, message):
    pending = {key: set(edges(row)) for key, row in records.items()}
    while pending:
        roots = {key for key, parents in pending.items() if not parents}
        if not roots:
            raise ValueError(message)
        pending = {key: parents-roots for key, parents in pending.items() if key not in roots}


def _runs(data, quest):
    return data["scenario_progress"].setdefault("quest_runs", {}).setdefault(quest, [])


def _complete_stage(stage, checked):
    return all(key in checked or goal.get("optional", False) for key, goal in stage["goals"].items())


def stage_ready(stages, stage, checked):
    pending = set(stage.get("after", []))
    seen = set()
    while pending:
        key = pending.pop()
        seen.add(key)
        preceding = stages[key]
        if not _complete_stage(preceding, checked):
            return False
        pending.update(set(preceding.get("after", [])) - seen)
    return True


def _active_run(data, quest):
    runs = data.get("scenario_progress", {}).get("quest_runs", {}).get(quest, [])
    return runs[-1] if runs and runs[-1]["outcome"] is None else None


def change_quest(data, identity, quest, operation, *, goal=None, outcome=None, checked=True, override=False):
    a._gm(identity)
    _outside(data)
    candidate = deepcopy(data)
    config = model(candidate)["quests"].get(quest)
    if not config or candidate["scenario_progress"]["finished"]:
        raise ValueError("Задание недоступно")
    owner = config.get("character")
    run = _active_run(candidate, quest)
    if operation == "start":
        runs = _runs(candidate, quest)
        if run or len(runs) >= config.get("limit", 1):
            raise ValueError("Достигнут лимит прохождений или задание уже начато")
        if not override and not allows(candidate, owner, config.get("open")):
            raise ValueError("Условия открытия задания не выполнены")
        if not override and not eco.scenario_allowed(candidate, "quest", quest):
            raise ValueError("Условия репутации задания не выполнены")
        runs.append(dict(started=model(candidate)["time"], checked=[], outcome=None))
        candidate["scenario_progress"]["quests"][quest] = "Активен"
    elif run is None:
        raise ValueError("Сначала начните прохождение задания")
    elif operation == "goal":
        a._boolean(checked, "Отметка цели")
        stage = next((row for row in config["stages"].values() if goal in row["goals"]), None)
        if stage is None:
            raise ValueError("Цель не найдена")
        if not override and not stage_ready(config["stages"], stage, run["checked"]):
            raise ValueError("Предыдущие этапы ещё не завершены")
        values = set(run["checked"])
        if checked:
            values.add(goal)
        else:
            values.discard(goal)
        run["checked"] = sorted(values)
    elif operation == "finish":
        record = config["outcomes"].get(outcome)
        if not record:
            raise ValueError("Исход не найден")
        if not override and (not allows(candidate, owner, record.get("condition"))
                or record["status"] == SUCCESS and (
                    not allows(candidate, owner, config.get("complete"))
                    or any(not _complete_stage(stage, run["checked"]) for stage in config["stages"].values()))):
            raise ValueError("Условия выбранного исхода не выполнены")
        reason = _scenario(candidate)["quests"][quest]["name"]
        _grant(candidate, identity, owner, record.get("reward", {}), reason)
        run = _active_run(candidate, quest)
        run.update(outcome=outcome, finished=model(candidate)["time"])
        candidate["scenario_progress"]["quests"][quest] = record["status"]
        if record["status"] == SUCCESS:
            eco.scenario_rewards(candidate, identity, "quest", quest)
        log_auto(candidate, "quest", reason, record["name"], quests=[quest])
    else:
        raise ValueError("Неизвестная операция задания")
    items._publish(data, candidate)


def _grant(data, identity, owner, reward, reason):
    from kalista_characters import HERO_ID
    recipients = [owner] if owner else [key for key, actor in data["characters"].items()
                                      if key == HERO_ID or actor.get("sheet_profile")]
    grant_rewards(data, identity, recipients, reward, reason, reputation_owners=[owner])


def grant_rewards(data, identity, recipients, reward, reason, *, reputation_owners=None):
    """Apply validated rewards to an operation's working copy."""
    from kalista_item_loot import _queue
    from kalista_progression import advance_levels
    from kalista_skills import sync_actor, _entries

    a._gm(identity)
    _reward(data, reward)
    if reward.get("items"):
        items.grant_items(data, identity, recipients, reward["items"])
    for key in recipients:
        actor = items._sheet(data, key)
        if reward.get("xp"):
            sheet = actor.get("sheet_profile") or actor
            sheet["xp"] += reward["xp"]
            advance_levels(sheet)
            token = next(token for token, char in character_bindings(data).items() if key == char)
            items._refresh(data, actor, token)
            sync_actor(actor, _entries(token, actor))
        if reward.get("currency"):
            eco.adjust_currency(data, identity, key, reward["currency"], reason=reason)
        for field, operation in (("abilities", a.assign_ability), ("resources", a.assign_resource)):
            for ident in reward.get(field, []):
                if ident not in data["characters"][key].get(a.OWNER_STATE, {}).get(field, {}):
                    operation(data, identity, key, ident)
        for faction, rank in reward.get("memberships", {}).items():
            eco.membership(data, identity, key, faction, rank, reason=reason, override=True)
    for owner in recipients if reputation_owners is None else reputation_owners:
        for target, change in reward.get("reputation", {}).items():
            eco.adjust_reputation(data, identity, target, change, character=owner, reason=reason)
    for table in reward.get("loot", []):
        _queue(data, table, uuid4().hex)
    for key, value in reward.get("flags", {}).items():
        _set_flag(data, key, value)
    for key in reward.get("locations", []):
        model(data)["locations"][key]["public"] = True
    for key in reward.get("scenes", []):
        if key not in model(data)["opened"]:
            model(data)["opened"].append(key)


def create_quest(data, identity, name, description, scene_id, config):
    from kalista_scenarios import put_quest, revise_scenario, update_scene

    a._gm(identity)
    _outside(data)
    definition = deepcopy(_scenario(data))
    if not definition:
        raise ValueError("Сначала установите сценарий")
    a._reference(scene_id, definition["scenes"], "Сцена задания")
    candidate = deepcopy(data)
    ident = uuid4().hex
    put_quest(definition, identity, ident, name, description)
    scene = definition["scenes"][scene_id]
    update_scene(definition, identity, scene_id, quest_ids=[*scene["quest_ids"], ident])
    revise_scenario(candidate, identity, definition)
    _edit(candidate)["quests"][ident] = deepcopy(config)
    items._publish(data, candidate)
    return ident


def quest_public(data, quest, character):
    config = model(data)["quests"].get(quest)
    if not config:
        return True
    owner = config.get("character")
    progress = data["scenario_progress"]
    return ((not owner or owner == character)
            and allows(data, character if owner else None, config.get("open"))
            and progress["quests"][quest] in {"Активен", SUCCESS, FAILURE})


def public_goals(data, quest):
    config = model(data)["quests"].get(quest, {})
    run = _active_run(data, quest)
    if not run:
        runs = data.get("scenario_progress", {}).get("quest_runs", {}).get(quest, [])
        if not runs:
            return []
        run = runs[-1]
    return [dict(name=goal["name"], done=key in run["checked"], optional=goal.get("optional", False))
            for stage in config.get("stages", {}).values()
            if stage_ready(config["stages"], stage, run["checked"])
            for key, goal in stage["goals"].items() if goal.get("public", True)]


def _chronicle(data, row):
    a._object(row, {"title", "time", "public"}, "Запись летописи",
              {"text", "location", "participants", "quests", "consequences", "category"})
    a._text(row["title"], "Название события", required=True)
    a._integer(row["time"], "Время события")
    a._boolean(row["public"], "Видимость события")
    for field in ("text", "category", "consequences"):
        a._text(row.get(field, ""), field)
    if row.get("location"):
        a._reference(row["location"], model(data)["locations"], "Место события")
    items._refs(row.get("participants", []), data["characters"], "Участники события")
    items._refs(row.get("quests", []), _scenario(data).get("quests", {}), "Квесты события")


def log_auto(data, event, title, text="", **fields):
    if KEY in data and model(data)["auto"].get(event, False):
        state = model(data)
        if state["current"]:
            fields.setdefault("location", state["current"])
        state["chronicle"].append(dict(title=title, text=text, category=event, time=state["time"],
                                       public=False, **fields))


def log_event(data, identity, record, *, index=None):
    a._gm(identity)
    candidate = deepcopy(data)
    state = _edit(candidate)
    row = {**deepcopy(record), "time": record.get("time", state["time"])}
    _chronicle(candidate, row)
    if index is None:
        state["chronicle"].append(row)
    else:
        a._integer(index, "Номер записи", 0, len(state["chronicle"])-1)
        state["chronicle"][index] = row
    items._publish(data, candidate)


def _set_flag(data, key, value):
    state = _edit(data)
    before = state["flags"].get(key)
    state["flags"][key] = value
    if type(before) is not type(value) or before != value:
        log_auto(data, "flag", f"Состояние мира · {key}", str(value))


def set_flag(data, identity, key, value):
    a._gm(identity)
    a._id(key, "Флаг")
    _scalar(value)
    candidate = deepcopy(data)
    _set_flag(candidate, key, value)
    items._publish(data, candidate)


def set_time(data, identity, value, *, absolute=False):
    a._gm(identity)
    _outside(data)
    a._integer(value, "Игровые минуты")
    candidate = deepcopy(data)
    state = _edit(candidate)
    before = state["time"]
    state["time"] = value if absolute else before+value
    days = state["time"]//1440 - before//1440
    if days > 0 and eco.KEY in candidate:
        eco.advance_period(candidate, identity, days)
    items._publish(data, candidate)


def configure(data, identity, collection, record, ident=None):
    a._gm(identity)
    _outside(data)
    candidate = deepcopy(data)
    state = _edit(candidate)
    if collection == "auto":
        state["auto"] = deepcopy(record)
    elif collection in {"locations", "quests", "routes"}:
        ident = ident or uuid4().hex
        a._id(ident, "ID определения мира")
        state[collection][ident] = deepcopy(record)
    else:
        raise ValueError("Неизвестный раздел мира")
    items._publish(data, candidate)
    return ident


def delete_location(data, identity, ident):
    a._gm(identity)
    _outside(data)
    candidate = deepcopy(data)
    state = model(candidate)
    a._reference(ident, state["locations"], "Локация")
    del state["locations"][ident]
    items._publish(data, candidate)


def route_allowed(data, source, target):
    return all(allows(data, row.get("character"), row["condition"]) for row in model(data)["routes"].values()
               if row["from"] == source and row["to"] == target)


def validate(data):
    state = model(data)
    a._object(state, set(model({})), "Мир кампании")
    a._integer(state["version"], "Версия мира", 1, 1)
    a._integer(state["time"], "Игровые минуты")
    locations = a._mapping(state["locations"], "Локации")
    if state["current"]:
        a._reference(state["current"], locations, "Текущая локация")
    elif state["current"] != "":
        raise ValueError("Неверная текущая локация")
    for row in locations.values():
        _location(data, row)
    _acyclic(locations, lambda row: [row["parent"]] if row.get("parent") else [], "Цикл локаций")
    for key, row in a._mapping(state["maps"], "Карты мира").items():
        a._object(row, {"name", "public"}, "Карта", {"image", "width", "height"})
        a._text(row["name"], "Название карты", required=True)
        a._boolean(row["public"], "Открытая карта")
        if "image" in row:
            if not isinstance(row["image"], str) or len(row["image"]) > (MAX_IMAGE+2)//3*4:
                raise ValueError("Слишком большой фон карты")
            try:
                payload = base64.b64decode(row["image"], validate=True)
            except (TypeError, ValueError) as exc:
                raise ValueError("Повреждён фон карты") from exc
            image = _image(payload)
            if image.size != (row.get("width"), row.get("height")) or key not in data["battle_maps"]["calibrations"]:
                raise ValueError("Размеры или масштаб карты не совпадают")
        else:
            from kalista_map_background import map_records

            a._reference(key, map_records(), "Карта библиотеки")
    for key, rows in a._mapping(state["objects"], "Объекты мира").items():
        a._reference(key, _card_maps(data), "Карта объектов")
        walls = data["battle_maps"].get("obstacles", {}).get("map:"+key, [])
        indexed = {wall["id"]: wall for wall in walls if wall["id"].startswith("world:")}
        expected = set()
        for ident, row in a._mapping(rows, "Объекты карты").items():
            _object(data, row)
            if row["kind"] == "Преграда":
                wall_id = "world:"+ident
                expected.add(wall_id)
                check = dict(id=wall_id, name=row["name"], first=point(row["position"]), second=point(row["second"]),
                             movement=row.get("movement", True), attacks=row.get("attacks", True))
                if indexed.get(wall_id) != check:
                    raise ValueError("Преграды мира и карты расходятся")
        if expected != indexed.keys():
            raise ValueError("Осиротевшая преграда мира")
    for key, row in a._mapping(state["npcs"], "NPC мира").items():
        a._reference(key, {npc["id"] for npc in data["npcs"]}, "NPC мира")
        _npc_meta(data, row)
    for key, value in a._mapping(state["flags"], "Флаги").items():
        _scalar(value)
    definitions = _scenario(data)
    for key, row in a._mapping(state["quests"], "Расширения квестов").items():
        a._reference(key, definitions.get("quests", {}), "Квест сценария")
        _quest(data, row)
    for key, runs in a._mapping(data.get("scenario_progress", {}).get("quest_runs", {}), "Прохождения квестов").items():
        a._reference(key, state["quests"], "Квест прохождения")
        config = state["quests"][key]
        a._sequence(runs, "Прохождения квеста")
        if len(runs) > config.get("limit", 1):
            raise ValueError("Лимит меньше числа уже начатых прохождений")
        goals = {goal for stage in config["stages"].values() for goal in stage["goals"]}
        for index, run in enumerate(runs):
            a._object(run, {"started", "checked", "outcome"}, "Прохождение", {"finished"})
            a._integer(run["started"], "Начало прохождения")
            items._refs(run["checked"], goals, "Выполненные цели")
            if run["outcome"] is not None:
                a._reference(run["outcome"], config["outcomes"], "Сохранённый исход")
                a._integer(run.get("finished"), "Завершение прохождения")
            elif index != len(runs)-1 or "finished" in run:
                raise ValueError("У квеста может быть только одно текущее прохождение")
    items._refs(state["opened"], definitions.get("scenes", {}), "Открытые сцены")
    for row in a._mapping(state["routes"], "Условия переходов").values():
        a._object(row, {"from", "to", "condition"}, "Условие перехода", {"character"})
        scenes = definitions.get("scenes", {})
        a._reference(row["from"], scenes, "Сцена перехода")
        a._reference(row["to"], {rule["to"] for rule in scenes[row["from"]]["transitions"]}, "Переход")
        if "character" in row:
            a._reference(row["character"], data["characters"], "Участник перехода")
        _conditions(data, row["condition"])
    a._sequence(state["chronicle"], "Летопись")
    for row in state["chronicle"]:
        _chronicle(data, row)
    a._object(state["auto"], (), "Автоматические события", EVENTS)
    for enabled in state["auto"].values():
        a._boolean(enabled, "Автоматическое событие")


def public_state(data, identity, character=None):
    from kalista_auth import require_character

    if not isinstance(identity, Identity) or identity.role not in {"gm", "player"} or (identity.role == "gm" and identity.controller_id != "gm"):
        raise ValueError("Требуется авторизация")
    if character is not None:
        require_character(data, identity, character)
    state = model(data)
    locations = {key: dict(name=row["name"], description=row.get("description", ""), kind=row["kind"],
                           maps=[ident for ident in row.get("maps", []) if map_open(data, ident)])
                 for key, row in state["locations"].items() if location_public(data, key, character)}
    npcs = []
    for npc in data["npcs"]:
        ident = npc["id"]
        meta = state["npcs"].get(ident)
        if not npc_public(data, ident, character):
            continue
        places = [key for key in locations if ident in state["locations"][key].get("npcs", [])]
        if meta and meta.get("location") in locations:
            places.append(meta["location"])
        if not places and meta and not meta.get("location"):
            places.append("")
        for place in dict.fromkeys(places):
            npcs.append(dict(name=npc["name"], description=npc["description"], info=npc["public_notes"],
                             location=place, status=(meta or {}).get("status", "")))
    entries = [dict(title=row["title"], text=row.get("text", ""), time=row["time"],
                    category=row.get("category", ""), consequences=row.get("consequences", ""),
                    location=locations.get(row.get("location"), {}).get("name", ""))
               for row in state["chronicle"] if row["public"]]
    from kalista_scenarios import public_quests

    return dict(time=state["time"], locations=locations, npcs=npcs, chronicle=entries,
                quests=public_quests(data, character, all_open=True))


def write_operation(path, identity, expected_revision, operation, *args, **kwargs):
    a._gm(identity)
    if operation not in (configure, put_npc, select_location, save_map, map_visibility, put_object, delete_object,
                         place_actors, change_quest, create_quest, delete_location, set_flag, set_time, log_event):
        raise ValueError("Неизвестная операция мира")
    saved, current = read_state(path)
    if current != expected_revision:
        raise StaleState("Кампания изменилась. Обновите редактор мира")
    data = e.migrate_save(e.DEFAULT if saved is None else saved)
    result = operation(data, identity, *args, **kwargs)
    return result, write_state(path, data, current, e.migrate_save)
