"""Execute the schema-34 ability component inside an in-memory game operation."""
from contextvars import ContextVar
from copy import deepcopy
from datetime import datetime
from functools import wraps
import operator
import random
from uuid import uuid4

from kalista_abilities import COMPONENT, OWNER_STATE, SCOPES, SUPPORTED_STATS, preview_value, effective_resource_maximum
from kalista_auth import Identity, require_character
from kalista_characters import character_bindings

LIMIT = 256
DEPTH_LIMIT = 24
TIMED = "active_ability_effects"
MODIFIERS = {"stat_modifier", "outgoing_multiplier", "incoming_multiplier",
             "resistance_modifier", "ignore_defense"}
COMPARISONS = dict(eq=operator.eq, ne=operator.ne, lt=operator.lt, le=operator.le,
                   gt=operator.gt, ge=operator.ge)
_chain = ContextVar("ability_chain", default=None)


def in_operation():
    return _chain.get() is not None


def _sources(data, actor, *, inactive=False):
    personal = actor.get(OWNER_STATE, {}).get("abilities", {})
    yield from ((None, ident, state) for ident, state in personal.items())
    if "custom_items" in data:
        from kalista_items import ability_sources

        seen = set(personal)
        for source, ident, state in ability_sources(data, actor, inactive=inactive):
            if inactive or ident not in seen:
                seen.add(ident)
                yield source, ident, state


def _balance(data, actor, key):
    balance = actor.get(OWNER_STATE, {}).get("resources", {}).get(key)
    if balance is not None and key in actor.get("equipment_resources", ()):
        from kalista_items import resource_available

        if not resource_available(data, actor, key):
            return None
    return balance


def enabled(data):
    if any("enemy_template_state" in enemy for enemy in data["enemies"]):
        return True
    component = data.get(COMPONENT)
    if not component:
        return False
    actors = [actor for _, actor in _timed_actors(data)]
    if any(actor.get(TIMED) or actor.get(OWNER_STATE, {}).get("abilities")
           or actor.get(OWNER_STATE, {}).get("resources") for actor in actors):
        return True
    if "custom_items" in data:
        from kalista_items import consumable_sources

        return any(next(_sources(data, actor), None) or next(consumable_sources(actor), None)
                   for actor in actors)
    return False


def atomic(function):
    @wraps(function)
    def wrapped(data, *args, **kwargs):
        if _chain.get() is not None or not enabled(data):
            return function(data, *args, **kwargs)
        candidate = deepcopy(data)
        chain = {"id": uuid4().hex, "count": 0, "used": set(), "rules": set(), "log": [], "events": []}
        token = _chain.set(chain)
        try:
            result = function(candidate, *args, **kwargs)
            prune_timed(candidate)
            if chain["log"]:
                stamp = datetime.now().strftime("%H:%M:%S")
                candidate["combat_log"] = ([f"[{stamp}] {line}" for line in reversed(chain["log"])]
                                           + candidate["combat_log"])[:80]
            e.validate_current_save(candidate)
            data.clear()
            data.update(candidate)
            return result
        finally:
            _chain.reset(token)
    return wrapped


def _participant(data, token):
    return e.participant(data, token) if token is not None else None


def _alive(actor):
    return actor[e.hp_fields(actor)[0]] > 0


def _profile(actor):
    return actor.get("sheet_profile") or actor


def _owner_matches(owner, event, role="any"):
    source, target = event.get("source"), event.get("target")
    if role == "any":
        if event["trigger"] == "damage_dealt":
            return owner == source
        if event["trigger"] in {"damage_received", "hp_changed", "death"}:
            return owner == target
    if role == "source":
        return owner == source
    if role == "target":
        return owner == target
    return (source is None and target is None) or owner in (source, target)


def _condition(data, node, owner, event):
    if node is None:
        return True
    if "all" in node:
        return all(_condition(data, item, owner, event) for item in node["all"])
    if "any" in node:
        return any(_condition(data, item, owner, event) for item in node["any"])
    field = node["field"]
    if "actor" not in node:
        if field == "element" and "elements" in event:
            match = node["value"] in event["elements"]
            return match if node["op"] == "eq" else not match
        value = event.get(field)
    else:
        token = owner if node["actor"] == "owner" else event.get(node["actor"])
        actor = _participant(data, token)
        if actor is None:
            return False
        if field in {"hp", "hp_max", "hp_percent"}:
            current, maximum = (actor[key] for key in e.hp_fields(actor))
            value = {"hp": current, "hp_max": maximum, "hp_percent": 100 * current / maximum}[field]
        elif field == "level":
            value = _profile(actor).get("level")
        elif field == "resource":
            value = (_balance(data, actor, node["ref"]) or {}).get("current", 0)
        elif field == "has_status":
            value = any(item["kind"] == node["ref"] for item in actor.get("effects", ()))
        elif field == "has_ability":
            value = any(ident == node["ref"] for _, ident, _ in _sources(data, actor))
        else:
            entry = event.get("_assigned_entry")
            if token == owner and event.get("_assigned_ability") == node["ref"] and entry is not None:
                value = entry["uses"][node["scope"]]
            else:
                value = next((entry["uses"][node["scope"]] for _, ident, entry in _sources(data, actor)
                              if ident == node["ref"]), 0)
    return value is not None and COMPARISONS[node["op"]](value, node["value"])


def _source_limit(data, actor, ident, definition, assigned, source):
    entries = [assigned]
    if ident and "custom_items" in data and not (source or "").startswith("consume:"):
        entries.extend(entry for _, key, entry in _sources(data, actor, inactive=True)
                       if key == ident and entry is not assigned)
    if any(entry["cooldown_left"] for entry in entries):
        return "Способность на перезарядке"
    capacity = definition["charges"]
    if capacity and sum(capacity - entry["charges_left"] for entry in entries) >= capacity:
        return "Закончились заряды"
    if any(sum(entry["uses"][scope] for entry in entries) >= maximum
           for scope, maximum in definition["limits"].items()):
        return "Достигнут лимит применений"
    return None


def _eligible(data, owner, definition, event, assigned, *, source=None):
    actor = e.participant(data, owner)
    can_act = _alive(actor) or (event.get("trigger") == "death" and event.get("target") == owner)
    return (assigned is not None and can_act
            and (definition["activation"] == "passive" or not any(
                item["kind"] in {"fear", "freeze"} for item in actor.get("effects", ())))
            and assigned["enabled"] and definition["enabled"]
            and not _source_limit(data, actor, event.get("_assigned_ability"), definition, assigned, source)
            and all((_balance(data, actor, key) or {}).get("current", 0) >= cost
                    for key, cost in definition["costs"].items())
            and _condition(data, definition["conditions"], owner, event))


def _targets(data, selectors, owner, event):
    selected = []
    for selector in selectors:
        if selector in ("allies", "enemies"):
            side = e.combat_side(data, owner) == "Враг"
            selected.extend(token for token, actor in e.participants(data)
                            if (e.combat_side(data, token) == "Враг") == (side if selector == "allies" else not side)
                            and actor[e.hp_fields(actor)[0]] > 0
                            and token not in data.get("turn_excluded", ()))
        else:
            token = owner if selector == "owner" else event.get(selector)
            if token is not None and e.participant(data, token) is not None:
                selected.append(token)
    return list(dict.fromkeys(selected))


def _amount(actor, assigned, effect):
    return preview_value(effect["value"], _profile(actor).get("level", 1), effect.get("scaling"),
                         override=assigned["overrides"].get(effect["id"]))


def _resource(data, token, key, delta, *, clamp=False, origin="ability", dormant=False):
    actor = e.participant(data, token)
    record = actor.get(OWNER_STATE, {}).get("resources", {}).get(key) if dormant else _balance(data, actor, key)
    if record is None:
        raise ValueError(f"Ресурс {key} не назначен цели")
    maximum = effective_resource_maximum(data[COMPONENT]["resources"][key], record, _profile(actor).get("level", 1), actor, key)
    before = record["current"]
    after = before + delta
    if clamp:
        after = min(maximum, max(0, after))
    if not 0 <= after <= maximum:
        raise ValueError(f"Запас {key} вне допустимых границ")
    record["current"] = after
    resource_change(data, token, key, before, after, origin=origin)


def resource_change(data, token, key, before, after, *, origin="system"):
    if after != before:
        emit(data, "resource_restored" if after > before else "resource_spent",
             source=token, resource_id=key, amount=abs(after-before), origin=origin)


def _timed(data, token, owner, ability_id, effect, value, native=None, *, source=None):
    duration = effect.get("duration", {"unit": "permanent"})
    stack = effect.get("stacking", {"mode": "refresh", "limit": 1})
    rows = e.participant(data, token).setdefault(TIMED, [])
    matches = [row for row in rows if (row["owner"], row["ability"], row["effect"], row.get("item_source")) ==
               (owner, ability_id, effect["id"], source)]
    if len(matches) >= stack["limit"]:
        if stack["mode"] == "stack":
            return False
        _remove(data, token, matches[0], expired=False)
    row = dict(owner=owner, ability=ability_id, effect=effect["id"], kind=effect["kind"], value=value,
               duration=deepcopy(duration), left=duration.get("count", 0),
               applied_turn=data.get("turn_serial", 0), applied_round=data.get("round", 0))
    for key in ("stat", "element", "conditions", "resource"):
        if key in effect:
            row[key] = deepcopy(effect[key])
    if source is not None:
        row["item_source"] = source
    if native is not None:
        row["native"] = native
    rows.append(row)
    if effect["kind"] == "resource_max":
        _clamp_capacity(data, token, effect["resource"])
    return True


def _remove(data, token, row, *, expired=True):
    actor = e.participant(data, token)
    actor[TIMED].remove(row)
    if expired and row["kind"] == "resource_max":
        _clamp_capacity(data, token, row["resource"])
    if "native" in row:
        effects = actor.get("effects", [])
        native = next((effect for effect in effects if effect["id"] == row["native"]), None)
        if expired and native is not None and native["kind"] in {"fear", "freeze"}:
            actor["fear_immunity_turns"] = max(1, actor.get("fear_immunity_turns", 0))
        effects[:] = [effect for effect in effects if effect["id"] != row["native"]]
    # Keep an empty list while applying an effect so existing references remain valid.


def _clamp_capacity(data, token, key):
    actor = e.participant(data, token)
    balance = actor.get(OWNER_STATE, {}).get("resources", {}).get(key)
    if balance is None:
        raise ValueError("Ресурс эффекта не назначен цели")
    maximum = effective_resource_maximum(data[COMPONENT]["resources"][key], balance,
                                         _profile(actor).get("level", 1), actor, key)
    if balance["current"] > maximum:
        _resource(data, token, key, maximum - balance["current"], dormant=True)


def _weapon_target(data, owner, token):
    if owner == token or e.distance_between(data, owner, token) != "Ближняя":
        return False
    if data.get("distance_mode") != "meters":
        return True
    from kalista_obstacles import blocking_wall

    return not blocking_wall(data, data["positions"][owner], data["positions"][token])


def _effects(data, owner, definition, event, assigned, *, manual):
    actor = e.participant(data, owner)
    prepared = []
    for effect in definition["effects"]:
        targets = _targets(data, [effect["target"]] if "target" in effect else definition["targets"], owner, event)
        if effect["kind"] in {"damage", "counterattack"}:
            targets = [token for token in targets if _alive(e.participant(data, token))]
        if effect["kind"] == "counterattack" and effect.get("weapon"):
            targets = [token for token in targets if _weapon_target(data, owner, token)]
        if not targets:
            if manual:
                raise ValueError("У эффекта нет допустимой цели")
            return []
        value = _amount(actor, assigned, effect) if "value" in effect else 0
        prepared.append((effect, targets, value))
    return prepared


def _run(data, owner, ident, definition, event, assigned, *, manual=False, source=None):
    chain = _chain.get()
    key = (owner, ident)
    event = dict(event, _assigned_ability=ident, _assigned_entry=assigned)
    if key in chain["used"] or not _eligible(data, owner, definition, event, assigned, source=source):
        if manual:
            raise ValueError("Способность сейчас недоступна")
        return False
    prepared = _effects(data, owner, definition, event, assigned, manual=manual)
    if not prepared:
        return False
    if definition["chance"] == 0 or (definition["chance"] < 1 and random.random() >= definition["chance"]):
        return False
    chain["used"].add(key)
    assigned["cooldown_left"] = definition["cooldown"]
    if definition["charges"]:
        assigned["charges_left"] -= 1
    for scope in SCOPES:
        assigned["uses"][scope] += 1
    # Reserve the cost before publishing resource events so reactions see the actual balance.
    for resource, cost in definition["costs"].items():
        _resource(data, owner, resource, -cost)
    spells = [effect["damage_type"] for effect, _, value in prepared
              if effect.get("attack_type") == "spell" and value > 0]
    spell_event = dict(source=owner, attack_type="spell", origin="spell", ability_id=ident,
                       elements=list(dict.fromkeys(spells)))
    if spells:
        emit(data, "spell_cast", **spell_event)
    outcomes = [_apply(data, owner, ident, definition, effect, target, value, source=source)
                for effect, targets, value in prepared for target in targets]
    if spells:
        emit(data, "action_resolved", **spell_event)
    name = e.participant(data, owner)["name"]
    chain["log"].append(f"{name}: {definition['name']} · " + " · ".join(outcomes))
    return True


def _apply(data, owner, ident, definition, effect, token, value, *, source=None):
    target = e.participant(data, token)
    kind = effect["kind"]
    if kind in {"damage", "counterattack"}:
        if not _alive(target):
            return f"{target['name']}: цель уже повержена"
        if kind == "counterattack" and effect.get("weapon"):
            return _weapon_counter(data, owner, token, ident)
        spell = effect.get("attack_type") == "spell"
        event = attack_context(data, owner, token, effect["damage_type"],
                               "melee" if kind == "counterattack" else effect.get("attack_type"),
                               origin="counterattack" if kind == "counterattack" else "spell" if spell else "item" if source else "ability",
                               ability_id=ident)
        existing = before_attack(data, event) if kind == "counterattack" or spell else None
        if spell:
            from kalista_statuses import blind_chance

            chance = blind_chance(e.participant(data, owner))
            if chance and random.random() < chance:
                emit(data, "miss", **event)
                after_attack(data, event, existing)
                return f"{target['name']}: промах"
        if kind == "counterattack" or spell:
            emit(data, "hit", **event)
        if _alive(target):
            if spell:
                caster = e.participant(data, owner)
                power = max(0, caster.get("spell_power", 0) + stat_delta(data, owner, "spell_power", event) / 100)
                value = e.spell_raw(value, power)
            result = deal_damage(data, event, max(0, round(value)))
            outcome = e.damage_message(target["name"], result)
        else:
            outcome = f"{target['name']}: цель уже повержена"
        after_attack(data, event, existing)
        return outcome
    if kind == "heal":
        result = heal(data, owner, token, max(0, round(value)), origin="ability")
        return f"{target['name']}: +{result['restored']} HP"
    if kind == "resource_change":
        _resource(data, token, effect["resource"], round(value), clamp=effect.get("clamp", False))
        return f"{target['name']}: {effect['resource']} {round(value):+d}"
    if kind in MODIFIERS or kind == "resource_max":
        _supported_modifier(effect)
        applied = _timed(data, token, owner, ident, effect, value, source=source)
        return f"{target['name']}: {effect['id']}" if applied else f"{target['name']}: предел стаков"
    if kind == "remove_status":
        effects = target.get("effects", [])
        removed = {row["id"] for row in effects if row["kind"] == effect["status"]}
        effects[:] = [row for row in effects if row["id"] not in removed]
        target[TIMED] = [row for row in target.get(TIMED, []) if row.get("native") not in removed]
        return f"{target['name']}: снято статусов — {len(removed)}"
    else:
        status = "shield" if kind == "shield" else effect["status"]
        # Native statuses use their original mechanics. The custom clock owns expiry.
        periodic = status in {"dot", "hot", "weakness", "fear", "bleed", "chill", "freeze",
                              "slow", "armor_break", "blind"}
        payload = dict(kind=status, name=definition["name"], value=round(value),
                       duration=10**9 if periodic else None, element=effect.get("element", "Огонь"),
                       source=f"custom:{ident}:{effect['id']}")
        native = e.add_effect(target, payload, data["round"], stack=True)
        if native is None:
            return f"{target['name']}: статус отклонён штатной защитой"
        if not _timed(data, token, owner, ident, effect, value, native["id"], source=source):
            target["effects"].remove(native)
            return f"{target['name']}: предел стаков"
        return f"{target['name']}: {e.EFFECT_KINDS[status]}"


def _weapon_counter(data, owner, token, ident):
    from kalista_statuses import blind_chance, on_hit

    actor, target = e.participant(data, owner), e.participant(data, token)
    event = attack_context(data, owner, token, "Физический", "melee", origin="counterattack", ability_id=ident)
    existing = before_attack(data, event)
    chance = blind_chance(actor)
    if not _alive(actor) or not _alive(target):
        after_attack(data, event, existing)
        return "Контратака прервана"
    if chance and random.random() < chance:
        emit(data, "miss", **event)
        after_attack(data, event, existing)
        return "Контратака: промах из-за ослепления"
    if random.random() < e.evasion_chance(target):
        emit(data, "dodge", **event)
        after_attack(data, event, existing)
        return "Уклонение от контратаки"
    if target.get("ten_invis"):
        emit(data, "miss", **event)
        after_attack(data, event, existing, deferred=False)
        return "Контратака: цель невидима"
    raw = max(0, round(e.weapon_attack_amount(actor) + stat_delta(data, owner, "attack", event)))
    amount = e.outgoing_damage(actor, raw, "Физический")
    emit(data, "hit", **event)
    result = deal_damage(data, event, amount)
    sword = next((item for item in actor.get("actions", ()) if item.get("shared_attack")
                  and item["kind"] == "damage" and item.get("hit_effect")), {})
    logs = on_hit(target, sword, amount, data["round"])
    after_attack(data, event, existing)
    return " · ".join([e.damage_message(target["name"], result), *logs])


def _supported_modifier(effect):
    if effect["kind"] == "stat_modifier" and effect["stat"] not in SUPPORTED_STATS:
        raise ValueError(f"Поправка {effect['stat']} пока не подключена к боевому расчёту")


def _continuous(definition):
    return (definition["activation"] == "passive" and definition["chance"] == 1
            and not any(definition[key] for key in ("costs", "cooldown", "charges", "limits"))
            and all(effect["kind"] in MODIFIERS and "duration" not in effect
                    for effect in definition["effects"]))


def _owners(data):
    players = sorted(character_bindings(data).items(), key=lambda entry: entry[1])
    enemies = [(f"enemy:{row['id']}", f"enemy:{row['id']}") for row in data["enemies"]
               if "enemy_template_state" in row]
    return players + enemies


def _timed_actors(data):
    return e.participants(data) + [(f"npc:{npc['id']}", npc["combat"]) for npc in data["npcs"]]


def emit(data, trigger, **context):
    chain = _chain.get()
    if chain is None:
        return
    chain["count"] += 1
    events = chain["events"]
    if chain["count"] > LIMIT or len(events) >= DEPTH_LIMIT:
        raise ValueError("Превышен предел цепочки пользовательских событий")
    event = {key: value for key, value in context.items() if value is not None}
    event.update(trigger=trigger, chain_id=chain["id"], event_id=f"{chain['id']}:{chain['count']}")
    if events:
        event["parent_event_id"] = events[-1]
    events.append(event["event_id"])
    try:
        _dispatch(data, trigger, event)
    finally:
        events.pop()
    return event


def _dispatch(data, trigger, event, *, deferred=False):
    existing = {id(row) for _, actor in _timed_actors(data) for row in actor.get(TIMED, ())}
    definitions = data.get(COMPONENT, {}).get("abilities", {})
    for owner, character_id in _owners(data):
        actor = e.participant(data, owner)
        state = actor.get(OWNER_STATE, {})
        for source, ident, assigned in sorted(_sources(data, actor), key=lambda row: row[1]):
            definition = definitions[ident]
            if (definition["trigger"] == trigger and trigger != "manual" and not _continuous(definition)
                    and (definition.get("reaction_timing") == "after_attack") == deferred
                    and _owner_matches(owner, event, definition.get("trigger_actor", "any"))):
                _run(data, owner, ident, definition, dict(event, owner=character_id), assigned, source=source)
        if not deferred and _owner_matches(owner, event):
            for key in sorted(state.get("resources", {})):
                if _balance(data, actor, key) is not None:
                    _resource_rule(data, owner, key, trigger)
    if not deferred and trigger != "attack_attempt":
        consume(data, event, once=False, ordinal=existing)
        if "enemy_templates" in data:
            from kalista_enemy_templates import phase_event

            phase_event(data, event)



def _resource_rule(data, owner, key, trigger):
    definition = data[COMPONENT]["resources"][key]
    if trigger not in definition["reset"] and trigger not in definition["restore"]:
        return
    stamp = owner, key, _chain.get()["events"][-1]
    rules = _chain.get()["rules"]
    if stamp in rules:
        return
    rules.add(stamp)
    record = e.participant(data, owner)[OWNER_STATE]["resources"][key]
    if trigger in definition["reset"]:
        reset = definition["reset"][trigger]
        actor = e.participant(data, owner)
        maximum = effective_resource_maximum(definition, record, _profile(actor).get("level", 1), actor, key)
        value = {"empty": 0, "initial": definition["initial"], "maximum": maximum}[reset]
        _resource(data, owner, key, value - record["current"], clamp=True)
    else:
        _resource(data, owner, key, definition["restore"][trigger], clamp=True)


def prune_timed(data):
    for _, actor in _timed_actors(data):
        if TIMED in actor:
            active = {effect["id"] for effect in actor.get("effects", ())}
            actor[TIMED] = [row for row in actor[TIMED] if "native" not in row or row["native"] in active]
            if not actor[TIMED]:
                del actor[TIMED]


def validate_runtime(data):
    from kalista_abilities import _choice, _conditions, _duration, _id, _integer, _number, _object, _sequence, _text

    owners = dict(_owners(data))
    archived = {f"enemy:{row['id']}": row for row in data.get("defeated_enemies", ())
                if "enemy_template_state" in row}
    owners.update(archived)
    component = data[COMPONENT]
    for _, actor in _timed_actors(data):
        if TIMED not in actor:
            continue
        _sequence(actor[TIMED], "Действующие способности")
        natives = set()
        for row in actor[TIMED]:
            _object(row, {"owner", "ability", "effect", "kind", "value", "duration", "left",
                          "applied_turn", "applied_round"}, "Действующий эффект",
                    {"native", "stat", "element", "resource", "conditions", "item_source"})
            _choice(row["owner"], owners, "Владелец эффекта")
            _choice(row["ability"], component["abilities"], "Определение действующего эффекта")
            if "item_source" in row:
                _text(row["item_source"], "Источник предмета", required=True)
                from kalista_items import consumable_sources

                actor_owner = archived.get(row["owner"]) or e.participant(data, row["owner"])
                sources = [*_sources(data, actor_owner, inactive=True), *consumable_sources(actor_owner)]
                if not any(source == row["item_source"] and ident == row["ability"]
                           for source, ident, _ in sources):
                    raise ValueError("Неизвестный источник предмета")
            _id(row["effect"], "ID эффекта")
            _choice(row["kind"], MODIFIERS | {"status", "shield", "resource_max"}, "Вид действующего эффекта")
            _number(row["value"], "Величина эффекта")
            _duration(row["duration"], component["abilities"], component["resources"])
            _integer(row["left"], "Остаток длительности")
            expected = row["duration"].get("count", 0)
            if (expected and not 1 <= row["left"] <= expected) or (not expected and row["left"]):
                raise ValueError("Недопустимый остаток длительности")
            for key in ("applied_turn", "applied_round"):
                _integer(row[key], key)
            if row["kind"] in {"status", "shield"}:
                _id(row.get("native"), "Ссылка на статус")
                if row["native"] in natives:
                    raise ValueError("Повторяется ссылка на статус")
                natives.add(row["native"])
            elif "native" in row:
                raise ValueError("Поправка не может ссылаться на статус")
            if row["kind"] == "stat_modifier":
                _choice(row.get("stat"), SUPPORTED_STATS, "Поправка")
            if row["kind"] == "resource_max":
                _choice(row.get("resource"), actor.get(OWNER_STATE, {}).get("resources", {}), "Ресурс эффекта")
            if "conditions" in row:
                if row["kind"] != "ignore_defense":
                    raise ValueError("Фильтр недопустим у такого эффекта")
                _conditions(row["conditions"], component["abilities"], component["resources"])
            if "element" in row:
                _choice(row["element"], e.ELEMENTS if row["kind"] != "status" else e.DAMAGE_TYPES, "Стихия эффекта")
            if row["kind"] == "resistance_modifier":
                _choice(row.get("element"), e.ELEMENTS, "Сопротивление")
            if row["kind"] in {"outgoing_multiplier", "incoming_multiplier", "ignore_defense"}:
                _number(row["value"], "Множитель", 0, 100 if row["kind"] == "ignore_defense" else 1e12)


def lifecycle(data, trigger, token=None):
    if _chain.get() is None:
        return
    clock = {"turn_end": "personal_turns", "round_end": "rounds"}.get(trigger)
    for target, actor in _timed_actors(data):
        for row in list(actor.get(TIMED, ())):
            if row not in actor.get(TIMED, ()):
                continue
            if "native" in row and not any(effect["id"] == row["native"] for effect in actor.get("effects", ())):
                _remove(data, target, row)
                continue
            if clock == row["duration"]["unit"]:
                if clock == "personal_turns" and (target != token or row["applied_turn"] >= data["turn_serial"]):
                    continue
                if clock == "rounds" and row["applied_round"] >= data["round"]:
                    continue
                row["left"] -= 1
                if row["left"] == 0:
                    _remove(data, target, row)
            duration = row["duration"]
            if (row in actor.get(TIMED, ()) and trigger == "combat_end" and duration["unit"] != "permanent"
                    and not duration.get("keep_after_combat")):
                _remove(data, target, row)
            if trigger == "rest" and target == token and duration.get("end_on_rest"):
                _remove(data, target, row)
    scope = {"turn_start": "turn", "round_end": "round", "combat_start": "combat", "rest": "rest"}.get(trigger)
    for owner, _ in _owners(data):
        if token is not None and token != owner:
            continue
        actor = e.participant(data, owner)
        entries = list(_sources(data, actor, inactive=True))
        if "custom_items" in data:
            from kalista_items import consumable_sources

            entries.extend(consumable_sources(actor))
        for _, ident, assigned in entries:
            if scope:
                assigned["uses"][scope] = 0
            if trigger == "turn_start":
                assigned["cooldown_left"] = max(0, assigned["cooldown_left"] - 1)
            if trigger == "rest":
                assigned["charges_left"] = data[COMPONENT]["abilities"][ident]["charges"]
                assigned["cooldown_left"] = 0
    emit(data, trigger, source=token, origin="system")


def attack_context(data, source, target, damage_type, attack_type, *, origin="attack", ability_id=None):
    context = dict(source=source, target=target, damage_type=damage_type, attack_type=attack_type, origin=origin)
    if ability_id is not None:
        context["ability_id"] = str(ability_id)
    if damage_type in e.ELEMENTS:
        context["element"] = damage_type
    if not enabled(data):
        return context
    if target is not None and data.get("distance_mode") == "meters":
        from kalista_map import separation

        context["distance"] = separation({**data, "positions": deepcopy(data.get("positions", {}))}, source, target)
    elif target is not None:
        context["distance"] = 5 if e.distance_between(data, source, target) == "Ближняя" else 30
    return context


def consume(data, event, *, once=True, ordinal=None, preview=False):
    if _chain.get() is None and not preview:
        return
    for token, actor in _timed_actors(data):
        for row in list(actor.get(TIMED, ())):
            duration = row["duration"]
            unit = duration["unit"]
            if unit == "once":
                defensive = row["kind"] in {"incoming_multiplier", "resistance_modifier", "shield", "status"} or (
                    row["kind"] == "stat_modifier" and row["stat"] == "armor")
                matches = once and token == event.get("target" if defensive else "source")
            elif unit == "until_event":
                matches = (duration["event"] == event["trigger"]
                           and (row["owner"] == event.get("source") if duration["actor"] == "owner"
                                else token == event.get(duration["actor"]))
                           and _condition(data, duration.get("conditions"), row["owner"], event))
            else:
                continue
            if matches and (ordinal is None or id(row) in ordinal):
                _remove(data, token, row)


def before_attack(data, context):
    if _chain.get() is None:
        return None
    existing = {id(row) for _, actor in _timed_actors(data) for row in actor.get(TIMED, ())}
    return existing, emit(data, "attack_attempt", **context)


def after_attack(data, context, attempt, *, deferred=True):
    if attempt is None:
        return
    existing, event = attempt
    if deferred:
        events = _chain.get()["events"]
        events.append(event["event_id"])
        try:
            _dispatch(data, "attack_attempt", event, deferred=True)
        finally:
            events.pop()
    consume(data, dict(context, trigger="attack_attempt"), ordinal=existing)


def _modifiers(data, token, event):
    actor = e.participant(data, token)
    yield from (row for row in actor.get(TIMED, ()) if row["kind"] in MODIFIERS
                and _condition(data, row.get("conditions"), row["owner"], event))
    for owner, _ in _owners(data):
        source = e.participant(data, owner)
        for _, ident, assigned in _sources(data, source):
            definition = data[COMPONENT]["abilities"][ident]
            if not _continuous(definition) or not _eligible(data, owner, definition, event, assigned):
                continue
            for effect in definition["effects"]:
                selectors = [effect["target"]] if "target" in effect else definition["targets"]
                if token in _targets(data, selectors, owner, event) and _condition(
                        data, effect.get("conditions"), owner, event):
                    _supported_modifier(effect)
                    yield dict(effect, value=_amount(source, assigned, effect))


def stat_delta(data, token, stat, context):
    if not enabled(data):
        return 0
    return sum(row["value"] for row in _modifiers(data, token, context)
               if row["kind"] == "stat_modifier" and row["stat"] == stat)


def element_defense_factor(data, context, element):
    factor = 1.0
    for row in _modifiers(data, context["source"], dict(context, element=element, elements=[element])):
        if row["kind"] == "ignore_defense" and row.get("element") == element:
            factor *= 1 - row["value"] / 100
    return factor


def prepare_damage(data, context, amount, defense_factor=1.0, *, preview_target=None):
    target = e.participant(data, context["target"])
    if not enabled(data):
        return amount, target if preview_target is None else preview_target, defense_factor
    outgoing = incoming = 1.0
    ignore = 1.0
    source = context.get("source")
    for row in _modifiers(data, source, context) if source is not None else ():
        if row["kind"] == "outgoing_multiplier":
            outgoing *= row["value"]
        elif row["kind"] == "ignore_defense" and "element" not in row:
            ignore *= 1 - row["value"] / 100
    if source is not None and context["damage_type"] in e.ELEMENTS and not context.get("split_spell"):
        ignore *= element_defense_factor(data, context, context["damage_type"])
    target = dict(target if preview_target is None else preview_target)
    target["effects"] = list(target.get("effects", ()))
    for row in _modifiers(data, context["target"], context):
        if row["kind"] == "incoming_multiplier":
            incoming *= row["value"]
        elif row["kind"] == "stat_modifier" and row["stat"] == "armor":
            target["effects"].append(dict(kind="armor", value=row["value"]))
        elif row["kind"] == "resistance_modifier":
            target["effects"].append(dict(kind="resist", value=row["value"], element=row["element"]))
    if not 0 <= max(0, amount) * outgoing * incoming <= 10**12:
        raise ValueError("Итог пользовательских модификаторов урона вне диапазона")
    return max(0, round(amount * outgoing * incoming)), target, defense_factor * ignore


def preview_damage(data, context, amount, *, action=None, final=False, bypass=False):
    amount, target, factor = prepare_damage(data, context, amount)
    if action is not None:
        factor *= e.action_damage_factor(target, action)
    return e.damage_preview(target, amount, context["damage_type"], final=final,
                            bypass_shields=bypass, defense_factor=factor)


def deal_damage(data, context, amount, *, action=None, final=False, bypass=False):
    target = e.participant(data, context["target"])
    if _chain.get() is None:
        factor = e.action_damage_factor(target, action) if action is not None else 1.0
        return e.apply_damage(target, amount, context["damage_type"], final=final,
                              bypass_shields=bypass, defense_factor=factor)
    preview = preview_damage(data, context, amount, action=action, final=final, bypass=bypass)
    result = e.apply_damage(target, preview["incoming"], context["damage_type"], final=True,
                            bypass_shields=bypass, apply_stance=False)
    for key in ("raw", "final", "stance", "defense", "racial_reduction"):
        result[key] = preview[key]
    damage_events(data, context, result)
    return result


def damage_events(data, context, result):
    if _chain.get() is None:
        return
    hp_after = result["hp_after"]
    loss = result["hp_loss"]
    detail = dict(context, hp_lost=loss, hp_before=hp_after+loss, hp_after=hp_after,
                  amount=result["incoming"], absorbed=result["absorbed"])
    emit(data, "damage_dealt", **detail)
    emit(data, "damage_received", **detail)
    hp_change(data, context["target"], hp_after+loss, hp_after, context=context)


def hp_change(data, token, before, after, *, context=None):
    if _chain.get() is None or before == after:
        return
    detail = dict(context or {"source": token, "origin": "system"}, target=token,
                  hp_before=before, hp_after=after, hp_lost=max(0, before-after))
    emit(data, "hp_changed", **detail)
    if before and not after:
        emit(data, "death", **detail)


def heal(data, source, token, amount, *, origin="attack"):
    result = e.apply_healing(e.participant(data, token), amount)
    hp_change(data, token, result["hp_after"]-result["restored"], result["hp_after"],
              context={"source": source, "origin": origin})
    return result


@atomic
def gm_damage(data, target, amount, damage_type, *, final=False, bypass=False):
    return deal_damage(data, {"target": target, "damage_type": damage_type, "origin": "manual"},
                       amount, final=final, bypass=bypass)


@atomic
def gm_heal(data, target, amount):
    restored = heal(data, None, target, amount, origin="manual")
    if in_operation() and data["combat_active"]:
        e.refresh_turn_order(data)
    return restored


@atomic
def gm_mana(data, target, amount):
    actor = e.participant(data, target)
    before = actor.get("mana_current", 0)
    restored = e.restore_mana(actor, amount)
    resource_change(data, target, "mana", before, actor["mana_current"], origin="manual")
    return restored


@atomic
def notify_change(data, token, before_hp, before_mana, *, rest=False, origin="system"):
    """Integrate operations that already own a freshly validated working copy."""
    if not in_operation():
        return
    actor = e.participant(data, token)
    hp_change(data, token, before_hp, actor[e.hp_fields(actor)[0]], context={"origin": origin, "source": token})
    resource_change(data, token, "mana", before_mana, actor.get("mana_current", 0), origin=origin)
    if rest:
        lifecycle(data, "rest", token)
    if data["combat_active"]:
        e.refresh_turn_order(data)


def _activation(data, identity, character_id, ability_id, target, *, item=None, enemy_token=None):
    bindings = character_bindings(data)
    if not isinstance(identity, Identity) or (identity.role == "gm" and identity.controller_id != "gm"):
        raise ValueError("Требуется авторизованный контроллер")
    if enemy_token is None:
        require_character(data, identity, character_id)
        owner = next(token for token, key in bindings.items() if key == character_id)
    else:
        from kalista_enemy_templates import _gm_enemy

        _gm_enemy(data, identity, enemy_token)
        owner = enemy_token
    definition = data.get(COMPONENT, {}).get("abilities", {}).get(ability_id)
    if not definition or definition["trigger"] != "manual":
        raise ValueError("Способность не поддерживает ручную активацию")
    actor = e.participant(data, owner)
    if item is None:
        resolved = next(((source, state) for source, ident, state in _sources(data, actor)
                         if ident == ability_id), None)
        if resolved is None:
            raise ValueError("Способность не назначена персонажу")
        source, entry = resolved
    else:
        from kalista_items import INSTANCE

        source = f"consume:{item['id']}"
        entry = item[INSTANCE]["states"][ability_id]
    e.check_action_limit(data, owner, reaction=not definition.get("counts_action", True))
    if data["combat_active"] and (not e.get_current_actor(data) or e.actor_token(e.get_current_actor(data)) != owner):
        raise ValueError("Сейчас ход другого участника")
    if not _alive(actor):
        raise ValueError("У персонажа 0 HP")
    if not entry["enabled"] or not definition["enabled"]:
        raise ValueError("Способность отключена")
    problem = _source_limit(data, actor, ability_id, definition, entry, source)
    if problem:
        raise ValueError(problem)
    if any((_balance(data, actor, key) or {}).get("current", 0) < cost
           for key, cost in definition["costs"].items()):
        raise ValueError("Не хватает ресурса")
    event = dict(trigger="manual", origin="item" if item is not None else "manual",
                 source=owner, target=target, selected=target,
                 _assigned_ability=ability_id, _assigned_entry=entry)
    if not _condition(data, definition["conditions"], owner, event):
        raise ValueError("Условия активации не выполнены")
    for effect, targets, _ in _effects(data, owner, definition, event, entry, manual=True):
        if effect["kind"] in MODIFIERS:
            _supported_modifier(effect)
        if effect["kind"] in {"resource_change", "resource_max"}:
            for token in targets:
                if _balance(data, e.participant(data, token), effect["resource"]) is None:
                    raise ValueError("Ресурс эффекта не назначен цели")
    if not definition["chance"]:
        raise ValueError("Вероятность срабатывания равна 0%")
    return owner, definition, event, entry, source


def activation_problem(data, identity, character_id, ability_id, *, target=None):
    """Explain the current blocking rule without rolling or changing state."""
    try:
        _activation(data, identity, character_id, ability_id, target)
    except ValueError as exc:
        return str(exc)
    return None


@atomic
def activate(data, identity, character_id, ability_id, *, target=None):
    return _activate(data, identity, character_id, ability_id, target)


def _activate(data, identity, character_id, ability_id, target, *, item=None, enemy_token=None):
    owner, definition, event, entry, source = _activation(
        data, identity, character_id, ability_id, target, item=item, enemy_token=enemy_token)
    if not _run(data, owner, ability_id, definition, event, entry, manual=True, source=source):
        return False
    emit(data, "manual", origin=event["origin"], source=owner, target=target, ability_id=ability_id)
    actor = e.participant(data, owner)
    e.record_turn_action(data, owner, definition["name"], actor["name"], definition["name"],
                         counts=definition.get("counts_action", True))
    if data["combat_active"]:
        e.refresh_turn_order(data)
    return True


def activate_saved(path, identity, expected_revision, character_id, ability_id, *, target=None):
    from kalista_storage import StaleState, read_state, write_state

    saved, revision = read_state(path)
    if revision != expected_revision:
        raise StaleState("Кампания изменилась")
    if saved is None:
        raise ValueError("Кампания не найдена")
    data = e.migrate_save(saved)
    if not activate(data, identity, character_id, ability_id, target=target):
        return False, revision
    return True, write_state(path, data, revision, e.migrate_save)


@atomic
def _gm_resource_change(data, identity, character_id, resource, delta):
    if not isinstance(identity, Identity) or (identity.role, identity.controller_id) != ("gm", "gm"):
        raise ValueError("Изменение ресурса доступно ведущему")
    if type(delta) is not int or not delta:
        raise ValueError("Задайте ненулевое целое изменение")
    require_character(data, identity, character_id)
    owner = next(token for token, ident in character_bindings(data).items() if ident == character_id)
    _resource(data, owner, resource, delta, origin="manual")
    if data["combat_active"]:
        e.refresh_turn_order(data)
    actor = e.participant(data, owner)
    name = data[COMPONENT]["resources"][resource]["name"]
    stamp = datetime.now().strftime("%H:%M:%S")
    data["combat_log"].insert(0, f"[{stamp}] Ведущий · {actor['name']}: {name} {delta:+d}")
    del data["combat_log"][80:]


def change_resource_saved(path, identity, expected_revision, character_id, resource, delta):
    from kalista_storage import StaleState, read_state, write_state

    saved, revision = read_state(path)
    if revision != expected_revision:
        raise StaleState("Кампания изменилась")
    if saved is None:
        raise ValueError("Кампания не найдена")
    data = e.migrate_save(saved)
    _gm_resource_change(data, identity, character_id, resource, delta)
    return write_state(path, data, revision, e.migrate_save)


# Engine entry points import the decorators above while the engine is initialized.
import kalista_engine as e
