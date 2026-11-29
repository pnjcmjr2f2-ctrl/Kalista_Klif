"""Validate campaign character references and read their current metadata."""

from dataclasses import dataclass

from kalista_engine import participant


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


# Character ID -> (controller role, combat token, legacy slot)
_LEGACY_CHARACTERS = {
    "legacy:hero": ("gm", "player", ()),
    "legacy:companion": ("player", "ally", ("ally",)),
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
        except (KeyError, ValueError) as exc:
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
