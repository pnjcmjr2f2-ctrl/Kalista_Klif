"""Validate campaign character references and read their current metadata."""

import json
from dataclasses import dataclass
from uuid import UUID

from kalista_engine import DEFAULT, participant, validate_tree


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


COMPANION_ID = "legacy:companion"


# Character ID -> (controller role, combat token, legacy slot)
_LEGACY_CHARACTERS = {
    "legacy:hero": ("gm", "player", ()),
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
            if token != legacy_token or entry["legacy_slot"] != list(slot):
                raise ValueError("Неверная ссылка на исходного персонажа")
        elif entry["legacy_slot"] is not None:
            raise ValueError("Неизвестное расположение исходного персонажа")

        try:
            name = participant(data, token)["name"]
        except (KeyError, TypeError, ValueError) as exc:
            raise ValueError("В реестре есть ссылка на отсутствующего персонажа") from exc
        if not isinstance(name, str):
            raise ValueError("В реестре есть ссылка на персонажа с неверным именем")

        ids.add(character_id)
        tokens.add(token)

    if not _LEGACY_CHARACTERS.keys() <= ids:
        raise ValueError("В реестре отсутствуют исходные персонажи")
    return entries


def initialize_character_registry(data: dict, *, required: bool = False) -> None:
    """Validate references and add the registry to an in-memory migrated state."""
    data[REGISTRY_FIELD] = _character_entries(data, required=required)


def list_characters(data: dict) -> tuple[CharacterInfo, ...]:
    """Return character metadata with names read from current participant records."""
    return tuple(
        CharacterInfo(
            character_id=entry["character_id"],
            name=participant(data, entry["combat_token"])["name"],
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
    for entry in _character_entries(data, required=True):
        if entry["character_id"] == character_id and entry["legacy_slot"] == ["ally"]:
            return participant(data, entry["combat_token"])
    raise ValueError("ID не принадлежит персонажу из слота ally")


def _copy_ally(ally: dict) -> dict:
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
