"""Seeded draft generation on top of the standard enemy generator."""
from copy import deepcopy
from random import Random

import kalista_abilities as a
import kalista_enemy_templates as enemies
import kalista_engine as e
import kalista_items as items

PROFILES = {
    "warrior": ("Воин", {"hp_max": 1.1, "attack_damage": 1.15}, "Натиск", "Ближняя", "Физический", ["martial", "weapon"]),
    "guardian": ("Защитник", {"hp_max": 1.3, "armor": 1.3, "attack_damage": .8}, "Удар щитом", "Ближняя", "Физический", ["guard", "armor"]),
    "assassin": ("Убийца", {"hp_max": .8, "initiative": 1.4, "attack_damage": 1.25}, "Выпад", "Ближняя", "Физический", ["stealth", "weapon"]),
    "ranger": ("Стрелок", {"armor": .8, "initiative": 1.2}, "Выстрел", "Дальняя", "Физический", ["ranged"]),
    "mage": ("Маг", {"armor": .7, "attack_damage": 1.25}, "Чародейский снаряд", "Дальняя", "Огонь", ["magic"]),
    "hybrid": ("Гибрид", {"hp_max": .95, "initiative": 1.1}, "Стихийный удар", "Ближняя", "Воздух", ["magic", "martial"]),
}
GROUPS = {"stats": ("stats", "resists"), "actions": ("actions", "attack_type"),
          "properties": ("abilities", "resources", "equipment")}
STATS = ("hp_max", "armor", "attack_damage", "initiative")


def profiles(data):
    records = {key: dict(name=name, factors=factors, action=action, reach=reach, damage=damage, tags=tags)
               for key, (name, factors, action, reach, damage, tags) in PROFILES.items()}
    return {**records, **data.get(enemies.KEY, {}).get("archetypes", {})}


def presets(data):
    return data.get(enemies.KEY, {}).get("generation_profiles", {})


def validate_preset(data, record):
    a._object(record, {"name", "level", "difficulty", "size", "budget", "max_abilities", "max_properties", "categories"},
              "Профиль генерации", {"archetype"})
    a._text(record["name"], "Название профиля генерации", required=True)
    a._integer(record["level"], "Уровень", 1, a.MAX_LEVEL)
    a._choice(record["difficulty"], enemies.DIFFICULTIES, "Сложность")
    a._integer(record["size"], "Размер группы", 1, 24)
    a._number(record["budget"], "Бюджет", 0)
    a._integer(record["max_abilities"], "Лимит способностей", 0, 50)
    a._integer(record["max_properties"], "Лимит особых свойств", 0, 50)
    a._sequence(record["categories"], "Категории предметов")
    for category in record["categories"]:
        a._choice(category, items.CATEGORIES, "Категория предмета")
    if len(record["categories"]) != len(set(record["categories"])):
        raise ValueError("Повторяется категория предмета")
    if "archetype" in record:
        a._reference(record["archetype"], profiles(data), "Архетип")


def put_preset(data, identity, record, *, ident=None):
    from uuid import uuid4

    a._gm(identity)
    items._outside(data)
    validate_preset(data, record)
    candidate = deepcopy(data)
    if ident is not None:
        a._reference(ident, presets(data), "Профиль генерации")
    ident = ident or uuid4().hex
    catalogue = candidate.setdefault(enemies.KEY, {"version": 1, "templates": {}})
    catalogue.setdefault("generation_profiles", {})[ident] = deepcopy(record)
    items._publish(data, candidate)
    return ident


def validate_profile(row):
    a._object(row, {"name", "factors", "action", "reach", "damage", "tags"}, "Профиль архетипа",
              {"resists", "abilities", "equipment"})
    a._text(row["name"], "Название", required=True)
    a._text(row["action"], "Действие", required=True)
    a._object(row["factors"], (), "Множители", STATS)
    for value in row["factors"].values():
        a._number(value, "Множитель характеристики", .5, 1.5)
    a._choice(row["reach"], {"Ближняя", "Дальняя", "Любая"}, "Дальность")
    a._choice(row["damage"], e.DAMAGE_TYPES, "Тип урона")
    enemies.validate_metadata({"tags": row["tags"]})
    enemies._resists(row.get("resists", {}))
    for field in ("abilities", "equipment"):
        a._sequence(row.get(field, []), "Предпочтения")
        for value in row.get(field, []):
            a._id(value, "Компонент")


def _eligible(metadata, level, difficulty, archetype):
    return (metadata is not None and "power_cost" in metadata
            and metadata.get("archetype", "") in {"", archetype}
            and metadata.get("min_level", 1) <= level <= metadata.get("max_level", a.MAX_LEVEL)
            and (not metadata.get("difficulties") or difficulty in metadata["difficulties"]))


def _select(data, level, difficulty, archetype, profile, rng, budget, max_abilities, max_properties, categories):
    defs = items._abilities(data)["abilities"]
    templates = items._catalog(data)["templates"]
    candidates = []
    for key, row in defs.items():
        candidates.append(("abilities", key, row, {key}))
    for key, row in templates.items():
        if row["category"] not in categories or row["min_level"] > level:
            continue
        if row["slot"] and (row["bonuses"].keys() - enemies.BONUSES.keys() - set(e.ELEMENTS)):
            continue
        if row["use_ability"] is None and not row["slot"]:
            continue
        candidates.append(("equipment", key, row, set(items._use_ids(row))))
    rng.shuffle(candidates)
    candidates.sort(key=lambda entry: (entry[1] not in profile.get(entry[0], []),
                    not set(profile["tags"]).intersection(entry[2].get("metadata", {}).get("tags", []))))
    selected = {"abilities": [], "equipment": [], "resources": []}
    properties, sources, slots, tags, exclusions = set(), set(), set(), set(profile["tags"]), set()
    power = count = 0
    changed = True
    while changed:
        changed = False
        for kind, key, row, grants in candidates:
            if key in selected[kind]:
                continue
            meta = row.get("metadata")
            if not _eligible(meta, level, difficulty, archetype) or grants & sources:
                continue
            linked = [defs[ability].get("metadata") for ability in grants] if kind == "equipment" else []
            if any(not _eligible(record, level, difficulty, archetype) for record in linked):
                continue
            records = [meta, *linked]
            new_tags = {key, *grants, *(tag for record in records for tag in record.get("tags", []))}
            new_exclusions = {tag for record in records for tag in record.get("excludes", [])}
            if ((tags | new_tags) & new_exclusions or new_tags & exclusions
                    or any(not set(record.get("requires", [])) <= tags | new_tags for record in records)):
                continue
            resources = set(row.get("resources", []))
            for ability in grants:
                resources.update(defs[ability]["costs"])
            extra = resources - properties
            price = sum(record["power_cost"] for record in records)
            size = len(records) + len(extra)
            if power + price > budget or count + size > max_properties or len(sources | grants) > max_abilities:
                continue
            slot = row.get("slot")
            if slot and slot in slots:
                continue
            if slot:
                equipped = {ident for ident in selected["equipment"] if templates[ident]["slot"]} | {key}
                # Set thresholds have no generation cost metadata. Reserve them for manual drafts.
                if any(len(equipped.intersection(record["parts"])) >= record["tiers"][0]["count"]
                       for record in items._catalog(data)["sets"].values()):
                    continue
                slots.add(slot)
            selected[kind].append(key)
            sources.update(grants)
            properties.update(resources)
            power += price
            count += size
            tags.update(new_tags)
            exclusions.update(new_exclusions)
            changed = True
    selected["resources"] = sorted(properties)
    return selected, power


def selection_cost(data, result, *, categories, budget, max_abilities, max_properties):
    """Validate a combined fixed/generated selection against the same catalogue rules."""
    templates = items._catalog(data)["templates"]
    component = items._abilities(data)
    archetype = result["metadata"]["archetype"]
    tags = set(profiles(data)[archetype]["tags"])
    ability_ids = list(result.get("abilities", []))
    gear_ids = result.get("equipment", [])
    gear = [templates[key] for key in gear_ids]
    if any(row["category"] not in categories or row["min_level"] > result["level"] for row in gear):
        raise ValueError("Закреплённый предмет не подходит по уровню или категории")
    for row in gear:
        ability_ids.extend(items._use_ids(row))
    if len(ability_ids) != len(set(ability_ids)):
        raise ValueError("Закреплённые свойства дублируют способность")
    equipped = {key for key in gear_ids if templates[key]["slot"]}
    if any(len(equipped.intersection(record["parts"])) >= record["tiers"][0]["count"]
           for record in items._catalog(data)["sets"].values()):
        raise ValueError("Комплектные бонусы разрешены при ручной настройке")
    catalogue = gear + [component["abilities"][key] for key in ability_ids]
    tags.update([*ability_ids, *gear_ids])
    metadata = [row.get("metadata") for row in catalogue]
    if any(not _eligible(row, result["level"], result["difficulty"], archetype) for row in metadata):
        raise ValueError("Закреплённое свойство не подходит для параметров генерации")
    for row in metadata:
        tags.update(row.get("tags", []))
    if any(not set(row.get("requires", [])) <= tags or set(row.get("excludes", [])) & tags for row in metadata):
        raise ValueError("Закреплённые свойства несовместимы")
    power = sum(row["power_cost"] for row in metadata)
    if (power > budget or len(ability_ids) > max_abilities
            or len(metadata) + len(set(result.get("resources", []))) > max_properties):
        raise ValueError("Закреплённые свойства превышают бюджет генерации")
    return power


def generate(data, identity, *, level, difficulty, archetype=None, seed, budget=10,
             max_abilities=3, max_properties=6, categories=None, previous=None, locked=(), group=None):
    a._gm(identity)
    a._integer(level, "Уровень", 1, a.MAX_LEVEL)
    a._choice(difficulty, enemies.DIFFICULTIES, "Сложность")
    a._number(budget, "Бюджет", 0)
    a._integer(max_abilities, "Лимит способностей", 0, 50)
    a._integer(max_properties, "Лимит особых свойств", 0, 50)
    categories = items.CATEGORIES if categories is None else set(categories)
    if categories - items.CATEGORIES:
        raise ValueError("Неизвестная категория предметов")
    if previous:
        if group or "level" in locked:
            level = previous["level"]
        if group or "difficulty" in locked:
            difficulty = previous["difficulty"]
        if group or "metadata" in locked:
            archetype = previous.get("metadata", {}).get("archetype") or archetype
    rng = Random(seed)
    records = profiles(data)
    if archetype is not None and archetype not in records:
        raise ValueError("Неизвестный архетип")
    if group is not None and group not in GROUPS:
        raise ValueError("Неизвестная группа переброса")
    archetype = archetype or rng.choice(list(records))
    profile = records[archetype]
    base = e.gen_enemy(level, "Обычный", difficulty == "Элитный", difficulty == "Босс", rng=rng)
    result = dict(name=profile["name"], level=level, difficulty=difficulty, metadata={"archetype": archetype})
    result["stats"] = {key: max(1, round(base[key]*profile["factors"].get(key, 1)*rng.uniform(.9, 1.1)))
                       for key in STATS}
    result["resists"] = base["resists"] | profile.get("resists", {})
    result["attack_type"] = profile["damage"]
    action = e.action_template(profile["action"], shared_attack=True, reach=profile["reach"],
                               damage_type=profile["damage"])
    action["id"] = f"generated-{rng.getrandbits(64):016x}"
    result["actions"] = [action]
    selected, power = _select(data, level, difficulty, archetype, profile, rng, budget, max_abilities,
                              max_properties, categories)
    result.update(selected)
    if previous:
        requested = set(GROUPS[group]) if group else {field for fields in GROUPS.values() for field in fields}
        locked = {field for name in locked for field in GROUPS.get(name, (name,))}
        for key, value in previous.items():
            if key in locked or (group and key not in requested) or key not in result:
                result[key] = deepcopy(value)
        for key in set(locked) | (result.keys() - requested if group else set()):
            if key not in previous and key not in {"level", "difficulty", "metadata", "name"}:
                result.pop(key, None)
        if "scaling" in result and not group:
            result["scaling"] = {key: rule for key, rule in result["scaling"].items()
                                 if "stats" in locked or f"stats.{key}" in locked}
        for field in locked:
            section, separator, key = field.partition(".")
            if separator and section in {"stats", "resists"}:
                if key in previous.get(section, {}):
                    result.setdefault(section, {})[key] = previous[section][key]
                else:
                    result.get(section, {}).pop(key, None)
    power = selection_cost(data, result, categories=categories, budget=budget, max_abilities=max_abilities,
                           max_properties=max_properties)
    enemies._definition(data, result, enemies.definitions(data))
    return result, power
