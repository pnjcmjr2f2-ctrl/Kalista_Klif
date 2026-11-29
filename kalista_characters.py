"""Validate campaign character references and read their current metadata."""

import json
from copy import deepcopy
from dataclasses import dataclass
from uuid import UUID

from kalista_character_fields import KALISTA_ROOT_FIELDS


@dataclass(frozen=True)
class CharacterInfo:
    """Character identity is local to a campaign.

    An empty legacy slot denotes the game state root. None is reserved for
    characters without a legacy slot.
    """

    character_id: str
    name: str
    controller_role: str
    combat_token: str
    legacy_slot: tuple[str, ...] | None


HERO_ID = "legacy:hero"
COMPANION_ID = "legacy:companion"


# Character ID -> (controller role, combat token, legacy slot)
_LEGACY_CHARACTERS = {
    HERO_ID: ("gm", "player", ()),
    COMPANION_ID: ("player", "ally", ("ally",)),
}


REGISTRY_FIELD = "character_registry"
_FIELDS = {"character_id", "legacy_slot", "controller_role", "combat_token"}


def _legacy_entries():
    return [
        {"character_id": character_id, "legacy_slot": list(slot),
         "controller_role": role, "combat_token": token}
        for character_id, (role, token, slot) in _LEGACY_CHARACTERS.items()
    ]


def _character_entries(data: dict, *, required: bool = False) -> list[dict]:
    if REGISTRY_FIELD not in data:
        if required:
            raise ValueError("В сохранении отсутствует реестр персонажей")
        return _legacy_entries()

    entries = data[REGISTRY_FIELD]
    if not isinstance(entries, list):
        raise ValueError("Реестр персонажей должен быть списком")

    ids = set()
    tokens = set()
    for entry in entries:
        if not isinstance(entry, dict) or set(entry) != _FIELDS:
            raise ValueError("Неверные поля записи реестра персонажей")
        character_id = entry["character_id"]
        token = entry["combat_token"]
        if not isinstance(character_id, str) or not character_id.strip():
            raise ValueError("Неверный ID персонажа")
        if not isinstance(token, str) or not token.strip():
            raise ValueError("Неверный боевой токен персонажа")
        if entry["controller_role"] not in ("gm", "player"):
            raise ValueError("Неверная роль управления персонажем")
        if character_id in ids or token in tokens:
            raise ValueError("Повторяющийся ID или боевой токен в реестре персонажей")

        legacy = _LEGACY_CHARACTERS.get(character_id)
        if legacy is not None:
            _, legacy_token, slot = legacy
            expected_slot = None if _stored_in_roster(data, character_id) else list(slot)
            if token != legacy_token or entry["legacy_slot"] != expected_slot:
                raise ValueError("Неверная ссылка на исходного персонажа")
        elif entry["legacy_slot"] is not None:
            raise ValueError("Неизвестное расположение исходного персонажа")

        ids.add(character_id)
        tokens.add(token)

    if not _LEGACY_CHARACTERS.keys() <= ids:
        raise ValueError("В реестре отсутствуют исходные персонажи")
    return entries


def _legacy_target(data: dict, entry: dict) -> dict:
    target = data
    for slot in entry["legacy_slot"]:
        target = target.get(slot)
        if not isinstance(target, dict):
            raise ValueError("В реестре есть ссылка на отсутствующего персонажа")
    return target


def _stored_in_roster(data: dict, character_id: str) -> bool:
    version = data.get("schema_version", 5)
    return (character_id == HERO_ID and version >= 33
            or character_id == COMPANION_ID and version >= 34)


def _registered_target(data: dict, entry: dict) -> dict:
    character_id = entry["character_id"]
    if not _stored_in_roster(data, character_id):
        return _legacy_target(data, entry)
    roster = data.get("characters")
    target = roster.get(character_id) if isinstance(roster, dict) else None
    if not isinstance(target, dict):
        raise ValueError(f"В реестре отсутствуют данные персонажа {character_id}")
    root_fields = KALISTA_ROOT_FIELDS["character"] if character_id == HERO_ID else {"ally"}
    if data.keys() & root_fields:
        raise ValueError(f"Конфликт данных персонажа {character_id} в корне и реестре")
    return target


def _entry_name(data: dict, entry: dict) -> str:
    try:
        if entry["legacy_slot"] is None and entry["character_id"] not in _LEGACY_CHARACTERS:
            # Non-legacy entries can still describe existing enemies and NPCs.
            from kalista_engine import participant

            target = participant(data, entry["combat_token"])
        else:
            target = _registered_target(data, entry)
        name = target["name"]
    except (KeyError, TypeError, ValueError) as exc:
        raise ValueError("В реестре есть ссылка на отсутствующего персонажа") from exc
    if not isinstance(name, str):
        raise ValueError("В реестре есть ссылка на персонажа с неверным именем")
    return name


def _resolve_legacy_combatant(data: dict, combat_token: str, *, required: bool) -> dict:
    """Resolve a legacy combat token within the supplied state, without engine calls."""
    for entry in _character_entries(data, required=required):
        if entry["combat_token"] == combat_token and (entry["legacy_slot"] is not None or entry["character_id"] in _LEGACY_CHARACTERS):
            target = _registered_target(data, entry)
            if not isinstance(target.get("name"), str):
                raise ValueError("В реестре есть ссылка на персонажа с неверным именем")
            return target
    raise ValueError("Боевой токен не связан с исходным персонажем")


def initialize_character_registry(data: dict, *, required: bool = False) -> None:
    """Validate references and add the registry to an in-memory migrated state."""
    entries = _character_entries(data, required=required)
    for entry in entries:
        _entry_name(data, entry)
    data[REGISTRY_FIELD] = entries


def list_characters(data: dict) -> tuple[CharacterInfo, ...]:
    """Return character metadata with names read from current participant records."""
    return tuple(
        CharacterInfo(
            character_id=entry["character_id"],
            name=_entry_name(data, entry),
            controller_role=entry["controller_role"],
            combat_token=entry["combat_token"],
            legacy_slot=None if entry["legacy_slot"] is None else tuple(entry["legacy_slot"]),
        )
        for entry in _character_entries(data)
    )


def get_character(data: dict, character_id: str) -> CharacterInfo:
    """Return current metadata for an ID. Raise KeyError for an unknown ID."""
    for character in list_characters(data):
        if character.character_id == character_id:
            return character
    raise KeyError(character_id)


def _resolve_ally(data: dict, character_id: str) -> dict:
    if not isinstance(data, dict):
        raise ValueError("Состояние кампании должно быть объектом")
    if character_id != COMPANION_ID:
        raise ValueError("ID не принадлежит персонажу из слота ally")
    return _resolve_legacy_combatant(data, _LEGACY_CHARACTERS[character_id][1], required=True)


def _copy_ally(ally: dict) -> dict:
    from kalista_engine import DEFAULT, validate_tree

    if not isinstance(ally, dict) or not DEFAULT["ally"].keys() <= ally.keys():
        raise ValueError("Неполные данные персонажа ally")
    validate_tree(ally, DEFAULT["ally"], "ally")
    validate_tree(ally, {
        "actions": [{}], "effects": [{}], "skill_ranks": {}, "skill_points": 0,
        "sheet_profile": {
            "race": "", "class": "", "biography": "", "level": 0, "xp": 0,
            "stats": {}, "inventory": [{}], "equipment": [{}], "currency": {}, "quests": [{}],
        },
    }, "ally")
    try:
        copied = json.loads(json.dumps(ally, ensure_ascii=False, allow_nan=False))
        if copied != ally:
            raise ValueError("JSON изменяет тип поля")
    except (TypeError, ValueError, RecursionError) as exc:
        raise ValueError("Данные ally нельзя сериализовать в JSON без потерь") from exc
    return copied


def get_ally_state(data: dict, character_id: str) -> dict:
    """Read a detached copy of the ally referenced by the campaign registry."""
    return _copy_ally(_resolve_ally(data, character_id))


def _validate_campaign_id(campaign_id: str | None) -> None:
    if campaign_id is None:
        return  # The original campaign has no UUID.
    if isinstance(campaign_id, str):
        try:
            parsed = UUID(campaign_id)
        except ValueError:
            pass
        else:
            if parsed.version == 4 and parsed.hex == campaign_id:
                return
    raise ValueError("Неверный ID кампании")


def get_mutable_character(data: dict, character_id: str, *,
                          state_campaign_id: str | None, active_campaign_id: str | None) -> dict:
    """Return the live ally from a state whose campaign is still active.

    The caller supplies the campaign ID captured when it loaded the state, and
    the current active ID. Neither is stored in the game payload. None denotes
    the original campaign within the current installation. Resolve again after
    replacing or reloading the game state.
    """
    _validate_campaign_id(state_campaign_id)
    _validate_campaign_id(active_campaign_id)
    if state_campaign_id != active_campaign_id:
        raise ValueError("Состояние персонажа принадлежит другой кампании")
    return _resolve_ally(data, character_id)


def campaign_companion(data: dict, *, campaign_id: str | None) -> dict:
    """Resolve the companion in state already scoped to the active campaign."""
    return get_mutable_character(
        data, COMPANION_ID, state_campaign_id=campaign_id, active_campaign_id=campaign_id,
    )


def export_ally(data: dict, character_id: str, *, campaign_id: str | None) -> dict:
    """Make a detached record labeled with the caller's current campaign ID."""
    _validate_campaign_id(campaign_id)
    return {
        "character_id": character_id,
        "campaign_id": campaign_id,
        "state": get_ally_state(data, character_id),
    }


def ally_from_record(data: dict, record: dict, *, campaign_id: str | None) -> dict:
    """Validate a record against the destination registry and return its ally payload."""
    _validate_campaign_id(campaign_id)
    if not isinstance(record, dict) or set(record) != {"character_id", "campaign_id", "state"}:
        raise ValueError("Неверная структура записи персонажа")
    if record["campaign_id"] != campaign_id:
        raise ValueError("Запись персонажа принадлежит другой кампании")
    _resolve_ally(data, record["character_id"])
    return _copy_ally(record["state"])


def _copy_kalista_state(value: dict) -> dict:
    try:
        copied = json.loads(json.dumps(value, ensure_ascii=False, allow_nan=False))
        if copied != value:
            raise ValueError("JSON изменяет тип поля")
    except (TypeError, ValueError, RecursionError) as exc:
        raise ValueError("Данные Калисты и кампании должны сохраняться в JSON без потерь") from exc
    return copied


def _validate_kalista_state(state: dict) -> None:
    from kalista_engine import DEFAULT, validate_tree

    if state.get("schema_version") != 32:
        raise ValueError("Для выделения Калисты требуется сохранение схемы 32")
    _character_entries(state, required=True)
    if not DEFAULT.keys() <= state.keys():
        raise ValueError("В состоянии кампании отсутствуют обязательные поля")
    template = dict(DEFAULT, effects=[{}], actions=[{}], equipment_reserve=[{}],
                    skill_ranks={}, skill_points=0)
    validate_tree(state, template)


def extract_kalista(state: dict) -> tuple[dict, dict]:
    """Return a detached character record and the remaining schema-32 root."""
    if not isinstance(state, dict):
        raise ValueError("Состояние кампании должно быть объектом")
    copied = _copy_kalista_state(state)
    _validate_kalista_state(copied)
    fields = {key: copied.pop(key) for key in state if key in KALISTA_ROOT_FIELDS["character"]}
    return {"character_id": HERO_ID, "fields": fields}, copied


def restore_kalista(record: dict, remainder: dict) -> dict:
    """Rebuild root data by value, without recalculating or changing either input."""
    if (not isinstance(record, dict) or set(record) != {"character_id", "fields"}
            or record["character_id"] != HERO_ID or not isinstance(record["fields"], dict)):
        raise ValueError("Неверная запись Калисты")
    if not isinstance(remainder, dict):
        raise ValueError("Остаток состояния кампании должен быть объектом")
    fields = record["fields"]
    if fields.keys() & remainder.keys():
        raise ValueError("Конфликт корневых ключей при восстановлении Калисты")
    owned = KALISTA_ROOT_FIELDS["character"]
    if fields.keys() - owned or remainder.keys() & owned:
        raise ValueError("Поля Калисты находятся не в той части состояния")
    state = _copy_kalista_state({**remainder, **fields})
    _validate_kalista_state(state)
    return state



def promote_kalista(state: dict) -> dict:
    """Move the verified schema-32 hero into the schema-33 registry."""
    known = set().union(*KALISTA_ROOT_FIELDS.values())
    ambiguous = (state.keys() - known) | {
        key for key in KALISTA_ROOT_FIELDS["unclassified"] if state.get(key, "") != ""
    }
    if ambiguous:
        raise ValueError("Не определено расположение полей: " + ", ".join(sorted(ambiguous)))
    record, result = extract_kalista(state)
    result["schema_version"] = 33
    result["characters"] = {HERO_ID: record["fields"]}
    for entry in result[REGISTRY_FIELD]:
        if entry["character_id"] == HERO_ID:
            entry["legacy_slot"] = None
    return result


def demote_kalista(state: dict) -> dict:
    """Reconstruct the legacy layout for a compatible schema-33 payload."""
    if state.get("schema_version") != 33 or set(state.get("characters", {})) != {HERO_ID}:
        raise ValueError("Это состояние нельзя представить в схеме 32")
    caster = _resolve_legacy_combatant(state, "player", required=True)
    remainder = {key: value for key, value in state.items() if key != "characters"}
    remainder["schema_version"] = 32
    remainder[REGISTRY_FIELD] = [
        dict(entry, legacy_slot=[]) if entry["character_id"] == HERO_ID else entry
        for entry in state[REGISTRY_FIELD]
    ]
    return restore_kalista({"character_id": HERO_ID, "fields": caster}, remainder)


def promote_companion(state: dict) -> dict:
    """Move the entire companion payload, including extensions and the default ally."""
    if state.get("schema_version") != 33:
        raise ValueError("Для переноса спутника требуется схема 33")
    result = deepcopy(state)
    result["characters"][COMPANION_ID] = result.pop("ally")
    result["schema_version"] = 34
    for entry in result[REGISTRY_FIELD]:
        if entry["character_id"] == COMPANION_ID:
            entry["legacy_slot"] = None
    return result


def demote_companion(state: dict) -> dict:
    """Rebuild the schema-33 layout for compatible companion data."""
    if state.get("schema_version") != 34 or set(state.get("characters", {})) != {HERO_ID, COMPANION_ID}:
        raise ValueError("Это состояние нельзя представить в схеме 33")
    _resolve_ally(state, COMPANION_ID)
    result = deepcopy(state)
    result["ally"] = result["characters"].pop(COMPANION_ID)
    result["schema_version"] = 33
    for entry in result[REGISTRY_FIELD]:
        if entry["character_id"] == COMPANION_ID:
            entry["legacy_slot"] = ["ally"]
    return result
