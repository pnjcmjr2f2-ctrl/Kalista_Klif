"""Discover and initialize campaign saves under a trusted directory.

The caller configures the root. Only campaign IDs are taken as user input.
"""

import json
import re
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from pathlib import Path
from uuid import uuid4

from kalista_engine import migrate
from kalista_storage import atomic_text, locked, read_state, revision, write_state

_CAMPAIGN_ID = re.compile(r"[0-9a-f]{12}4[0-9a-f]{3}[89ab][0-9a-f]{15}")


def campaign_save_path(root: Path, campaign_id: str) -> Path:
    """Return the save path for a canonical UUID4 hex ID without creating files."""
    if not isinstance(campaign_id, str) or not _CAMPAIGN_ID.fullmatch(campaign_id):
        raise ValueError("Неверный ID кампании")

    root = Path(root).resolve()
    directory = root / campaign_id
    path = directory / "kalista_save.json"
    if directory.is_symlink() or path.is_symlink():
        raise ValueError("Символическая ссылка в пути сохранения кампании")
    return path


def list_campaigns(root: Path) -> list[str]:
    """List IDs with initialized saves. Missing roots yield an empty list."""
    root = Path(root).resolve()
    if not root.exists():
        return []

    ids = []
    for directory in root.iterdir():
        if not _CAMPAIGN_ID.fullmatch(directory.name):
            continue
        try:
            path = campaign_save_path(root, directory.name)
        except ValueError:
            continue
        if path.is_file():
            ids.append(directory.name)
    return sorted(ids)


def create_campaign(root: Path, initial_state: dict) -> str:
    """Reserve a unique directory and atomically initialize its save."""
    state = migrate(initial_state)
    root = Path(root).resolve()
    root.mkdir(mode=0o700, parents=True, exist_ok=True)

    while True:
        campaign_id = uuid4().hex
        directory = root / campaign_id
        try:
            directory.mkdir(mode=0o700)
        except FileExistsError:
            continue
        break

    # Storage keeps snapshots beside the save, so each campaign needs its own directory.
    write_state(campaign_save_path(root, campaign_id), state, revision(""), migrate)
    return campaign_id


class CampaignChanged(ValueError):
    """The session was opened under an earlier campaign selection."""


@dataclass(frozen=True)
class ActiveCampaign:
    campaign_id: str | None = None
    activation: str | None = None


class CampaignSelection:
    """Shared selection for all sessions of one game installation."""

    def __init__(self, legacy_save: Path, root: Path):
        self.legacy_save = legacy_save
        self.root = root
        self.marker = legacy_save.with_name("kalista_active_save.json")

    def save_path(self, campaign_id: str | None) -> Path:
        if campaign_id is None:
            return self.legacy_save
        path = campaign_save_path(self.root, campaign_id)
        if not path.is_file():
            raise ValueError("Кампания не найдена")
        return path

    def read(self) -> ActiveCampaign:
        if self.marker.is_symlink():
            raise ValueError("Файл выбора кампании является символической ссылкой")
        try:
            text = self.marker.read_text(encoding="utf-8")
        except FileNotFoundError:
            return ActiveCampaign()
        value = json.loads(text)
        if not isinstance(value, dict) or set(value) != {"campaign_id", "activation"}:
            raise ValueError("Неверные данные выбора кампании")
        active = ActiveCampaign(**value)
        if not isinstance(active.activation, str) or not _CAMPAIGN_ID.fullmatch(active.activation):
            raise ValueError("Неверная версия выбора кампании")
        self.save_path(active.campaign_id)
        return active

    @contextmanager
    def current(self, expected: ActiveCampaign):
        """Keep the active selection stable while an existing save operation runs."""
        with locked(self.marker):
            if self.read() != expected:
                raise CampaignChanged("Активная кампания изменилась")
            yield self.save_path(expected.campaign_id)

    def switch(self, expected: ActiveCampaign, target_id: str | None) -> ActiveCampaign:
        with self.current(expected) as source:
            saved, _ = read_state(source)
            if saved is not None and migrate(saved)["combat_active"]:
                raise ValueError("Во время боя нельзя переключать кампанию")
            target, _ = read_state(self.save_path(target_id))
            if target is None and target_id is not None:
                raise ValueError("Сохранение кампании пустое")
            if target is not None:
                migrate(target)
            if target_id == expected.campaign_id:
                return expected
            active = ActiveCampaign(target_id, uuid4().hex)
            atomic_text(self.marker, json.dumps(asdict(active), allow_nan=False))
            return active
