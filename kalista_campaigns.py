"""Discover and initialize campaign saves under a trusted directory.

The caller configures the root. Campaign IDs are the only user input used in paths.
"""

import json
import re
from contextlib import contextmanager
from dataclasses import asdict, dataclass, replace
from datetime import datetime, timezone
from tempfile import TemporaryDirectory
from pathlib import Path
from uuid import uuid4

from kalista_engine import DEFAULT, migrate_save
from kalista_storage import atomic_text, history_path, locked, read_state, revision, write_state

_CAMPAIGN_ID = re.compile(r"[0-9a-f]{12}4[0-9a-f]{3}[89ab][0-9a-f]{15}")


NAME_LIMIT = 80
DESCRIPTION_LIMIT = 240
_SAVE_NAME = "kalista_save.json"
_INFO_NAME = "campaign.json"


@dataclass(frozen=True)
class CampaignInfo:
    campaign_id: str | None
    name: str
    description: str = ""
    created_at: str | None = None
    archived: bool = False
    version: str | None = None


def _valid_id(value):
    return isinstance(value, str) and _CAMPAIGN_ID.fullmatch(value) is not None


def _campaign_root(root):
    root = Path(root)
    if root.is_symlink():
        raise ValueError("Каталог кампаний является символической ссылкой")
    return root.resolve()


def _campaign_text(value, limit, *, required=False):
    if not isinstance(value, str):
        raise ValueError("Ожидается текст")
    value = value.strip()
    if len(value) > limit or (required and not value):
        raise ValueError(f"Допустимая длина текста: {1 if required else 0}–{limit} символов")
    if any(not char.isprintable() for char in value):
        raise ValueError("Укажите текст без управляющих символов")
    return value


def campaign_save_path(root: Path, campaign_id: str) -> Path:
    """Return the save path for a canonical UUID4 hex ID without creating files."""
    if not _valid_id(campaign_id):
        raise ValueError("Неверный ID кампании")

    root = _campaign_root(root)
    directory = root / campaign_id
    path = directory / _SAVE_NAME
    snapshots = directory / "save_snapshots"
    files = (path, path.with_suffix(".json.lock"), path.with_suffix(".json.bak"), history_path(path))
    if directory.is_symlink() or snapshots.is_symlink() or any(file.is_symlink() for file in files):
        raise ValueError("Символическая ссылка в пути сохранения кампании")
    if any(snapshot.is_symlink() for snapshot in snapshots.glob("*.json")):
        raise ValueError("Символическая ссылка в снимках кампании")
    return path


def _read_info(path: Path, campaign_id: str) -> CampaignInfo:
    metadata = path.with_name(_INFO_NAME)
    if metadata.is_symlink():
        raise ValueError("Метаданные кампании являются символической ссылкой")
    try:
        text = metadata.read_text(encoding="utf-8")
    except FileNotFoundError:
        return CampaignInfo(campaign_id, f"Кампания {campaign_id}")

    value = json.loads(text)
    if not isinstance(value, dict) or set(value) != {
        "campaign_id", "name", "description", "created_at", "archived", "version"
    }:
        raise ValueError("Неверные метаданные кампании")
    info = CampaignInfo(**value)
    if info.campaign_id != campaign_id or type(info.archived) is not bool or not _valid_id(info.version):
        raise ValueError("Неверные метаданные кампании")
    _campaign_text(info.name, NAME_LIMIT, required=True)
    _campaign_text(info.description, DESCRIPTION_LIMIT)
    if info.created_at is not None:
        if not isinstance(info.created_at, str):
            raise ValueError("Неверная дата создания кампании")
        datetime.fromisoformat(info.created_at)
    return info


def campaign_catalog(root: Path) -> list[CampaignInfo]:
    """Discover published campaigns, including archives and saves from stage 1."""
    root = _campaign_root(root)
    if not root.exists():
        return []

    campaigns = []
    for directory in sorted(root.iterdir()):
        if not _valid_id(directory.name):
            continue
        try:
            path = campaign_save_path(root, directory.name)
        except ValueError:
            continue
        if path.is_file():
            campaigns.append(_read_info(path, directory.name))
    return campaigns


def list_campaigns(root: Path) -> list[str]:
    """List campaign IDs available for play."""
    return [info.campaign_id for info in campaign_catalog(root) if not info.archived]


def _write_info(path: Path, info: CampaignInfo):
    atomic_text(path.with_name(_INFO_NAME), json.dumps(asdict(info), ensure_ascii=False))


def _publish_campaign(root: Path, directory: Path, state: dict, info: CampaignInfo | None = None):
    # Move the entire directory into the registry only after both files are complete.
    with TemporaryDirectory(prefix=".creating-", dir=root) as temp:
        staging = Path(temp) / "campaign"
        staging.mkdir(mode=0o700)
        path = staging / _SAVE_NAME
        write_state(path, state, revision(""), migrate_save)
        if info is not None:
            _write_info(path, info)
        staging.rename(directory)


@contextmanager
def _registry(root):
    root = _campaign_root(root)
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    path = root / ".registry"
    if path.with_name(".registry.lock").is_symlink():
        raise ValueError("Файл блокировки реестра является символической ссылкой")
    with locked(path):
        yield root


def create_campaign(root: Path, initial_state: dict, *, name=None, description="") -> str:
    """Import a detached save under a fresh ID, with optional display metadata."""
    if name is not None:
        name = _campaign_text(name, NAME_LIMIT, required=True)
        description = _campaign_text(description, DESCRIPTION_LIMIT)
    state = migrate_save(initial_state)
    with _registry(root) as root:
        while True:
            campaign_id = uuid4().hex
            directory = root / campaign_id
            if not directory.exists() and not directory.is_symlink():
                break
        _publish_campaign(root, directory, state)
    return campaign_id


def create_named_campaign(root: Path, request_id: str, name: str, description: str = "") -> str:
    """Use one UUID per form submission so retries cannot create duplicates."""
    name = _campaign_text(name, NAME_LIMIT, required=True)
    description = _campaign_text(description, DESCRIPTION_LIMIT)
    if not _valid_id(request_id):
        raise ValueError("Неверный ID запроса")
    with _registry(root) as root:
        path = campaign_save_path(root, request_id)
        if path.parent.exists():
            if path.is_file():
                previous = _read_info(path, request_id)
                if previous.version is not None and (previous.name, previous.description) == (name, description):
                    return request_id
            raise ValueError("Этот запрос уже использован. Откройте новую форму создания")
        info = CampaignInfo(
            request_id, name, description, datetime.now(timezone.utc).isoformat(timespec="seconds"),
            version=uuid4().hex,
        )
        _publish_campaign(root, path.parent, migrate_save(DEFAULT), info)
        return request_id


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
        if _read_info(path, campaign_id).archived:
            raise ValueError("Кампания находится в архиве")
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
        if not _valid_id(active.activation):
            raise ValueError("Неверная версия выбора кампании")
        self.save_path(active.campaign_id)
        return active

    @contextmanager
    def current(self, expected: ActiveCampaign):
        """Keep the active selection stable while an existing save operation runs."""
        if self.marker.with_suffix(".json.lock").is_symlink():
            raise ValueError("Файл блокировки выбора является символической ссылкой")
        with locked(self.marker):
            if self.read() != expected:
                raise CampaignChanged("Активная кампания изменилась")
            yield self.save_path(expected.campaign_id)

    def switch(self, expected: ActiveCampaign, target_id: str | None) -> ActiveCampaign:
        with self.current(expected) as source:
            saved, _ = read_state(source)
            if saved is not None and migrate_save(saved)["combat_active"]:
                raise ValueError("Во время боя нельзя переключать кампанию")
            target, _ = read_state(self.save_path(target_id))
            if target is None and target_id is not None:
                raise ValueError("Сохранение кампании пустое")
            if target is not None:
                migrate_save(target)
            if target_id == expected.campaign_id:
                return expected
            active = ActiveCampaign(target_id, uuid4().hex)
            atomic_text(self.marker, json.dumps(asdict(active), allow_nan=False))
            return active

    def set_archived(self, expected: ActiveCampaign, info: CampaignInfo, archived: bool,
                     *, confirmation: str = ""):
        with self.current(expected):
            if info.campaign_id is None:
                raise ValueError("Исходную Калисту нельзя архивировать")
            if info.campaign_id == expected.campaign_id:
                raise ValueError("Активную кампанию нельзя архивировать")
            path = campaign_save_path(self.root, info.campaign_id)
            if not path.is_file():
                raise ValueError("Кампания не найдена")
            latest = _read_info(path, info.campaign_id)
            if latest != info:
                raise ValueError("Статус кампании уже изменился. Обновите список")
            if latest.archived == archived:
                return
            if archived and confirmation.strip() != latest.name:
                raise ValueError("Для архивирования введите название кампании")
            _write_info(path, replace(latest, archived=archived, version=uuid4().hex))
