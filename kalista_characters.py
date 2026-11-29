"""Read character metadata from the current campaign's game state."""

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


def get_character(data: dict, character_id: str) -> CharacterInfo:
    """Return current metadata for an ID. Raise KeyError for an unknown ID."""
    controller_role, combat_token, legacy_slot = _LEGACY_CHARACTERS[character_id]
    return CharacterInfo(
        character_id=character_id,
        name=participant(data, combat_token)["name"],
        controller_role=controller_role,
        combat_token=combat_token,
        legacy_slot=legacy_slot,
    )


def list_characters(data: dict) -> tuple[CharacterInfo, ...]:
    """Return playable characters in the supplied game state."""
    return tuple(get_character(data, character_id) for character_id in _LEGACY_CHARACTERS)
