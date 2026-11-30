"""Atomic shared state with revision checking and an inter-process lock."""
import hashlib
import json
import os
import tempfile
from contextlib import contextmanager
from pathlib import Path
import errno
import time

if os.name == "nt":
    import msvcrt
else:
    import fcntl
from datetime import datetime, timezone
from uuid import uuid4

class StaleState(ValueError):
    pass

def revision(text):
    return hashlib.sha256(text.encode('utf-8')).hexdigest()

class LockBusy(TimeoutError):
    """The lock is held by another process or handle."""


@contextmanager
def locked(path, *, timeout=None):
    """Lock a stable companion file. Never unlink it while readers can queue."""
    path = Path(path)
    deadline = None if timeout is None else time.monotonic() + timeout
    with path.with_suffix(path.suffix + '.lock').open('a+b') as handle:
        # Windows permits locking byte 0 even when it lies beyond EOF.
        if os.name == "nt":
            while True:
                try:
                    handle.seek(0)
                    msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                    break
                except OSError as exc:
                    if exc.errno not in (errno.EACCES, errno.EAGAIN, errno.EDEADLK):
                        raise
                    if deadline is not None and time.monotonic() >= deadline:
                        raise LockBusy("Файл занят другим экземпляром") from exc
                    time.sleep(.05)
            try:
                yield
            finally:
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
        elif deadline is None:
            fcntl.flock(handle, fcntl.LOCK_EX)
            yield
        else:
            while True:
                try:
                    fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError as exc:
                    if time.monotonic() >= deadline:
                        raise LockBusy("Файл занят другим экземпляром") from exc
                    time.sleep(.05)
            yield


def _save_text(path):
    return Path(path).read_bytes().decode("utf-8")


def migration_backup_path(path, target_version=33):
    if target_version not in (33, 34):
        raise ValueError("Неизвестная версия резервной копии миграции")
    return Path(path).with_suffix(f".pre-v{target_version}.json")


def _backup_before_upgrade(path, old, target_version):
    backup = migration_backup_path(path, target_version)
    if backup.is_symlink():
        raise ValueError("Резервная копия миграции является символической ссылкой")
    if backup.exists():
        if _save_text(backup) == old:
            return
        backup = path.with_suffix(f".pre-v{target_version}-{revision(old)}.json")
        if backup.is_symlink():
            raise ValueError("Резервная копия миграции является символической ссылкой")
        if backup.exists():
            if _save_text(backup) != old:
                raise ValueError("Резервная копия миграции не совпадает с исходником")
            return
    atomic_text(backup, old)


def load_current_state(path):
    """Migrate and commit an old save under revision checking; validate current saves."""
    from kalista_engine import CURRENT_SCHEMA_VERSION, migrate_save

    saved, expected = read_state(path)
    if saved is None:
        return None, expected
    candidate = migrate_save(saved)
    if saved.get("schema_version") != CURRENT_SCHEMA_VERSION:
        expected = write_state(path, candidate, expected, migrate_save)
    return candidate, expected


def read_state(path):
    path = Path(path)
    with locked(path):
        if not path.exists():
            return None, revision('')
        text = _save_text(path)
    state = json.loads(text)
    if not isinstance(state, dict):
        raise ValueError("Сохранение должно быть объектом")
    return state, revision(text)

def atomic_text(path, text):
    path = Path(path)
    temp = None
    try:
        with tempfile.NamedTemporaryFile('w', encoding='utf-8', newline='', dir=path.parent, delete=False) as handle:
            temp = Path(handle.name)
            handle.write(text); handle.flush(); os.fsync(handle.fileno())
        os.replace(temp, path)
    finally:
        if temp is not None: temp.unlink(missing_ok=True)

def write_state(path, state, expected_revision, validator):
    path = Path(path)
    payload = json.dumps(state, ensure_ascii=False, indent=2, allow_nan=False)
    validator(state)
    with locked(path):
        old = _save_text(path) if path.exists() else ''
        if revision(old) != expected_revision: raise StaleState('Другой экран уже изменил игру')
        if old == payload: return revision(old)
        if old:
            previous = json.loads(old)
            validated_previous = validator(previous)
            old_version = previous.get("schema_version", 5)
            new_version = state.get("schema_version", 5)
            if old_version >= 33 and new_version < old_version:
                raise ValueError("Запись старой схемы поверх новой запрещена")
            upgrading = new_version >= 33 and new_version > old_version
            if upgrading:
                _backup_before_upgrade(path, old, 33 if old_version < 33 else 34)
            snapshot_text(path, old, "auto")
            atomic_text(path.with_suffix(".json.bak"), old)
            entries = _history(path)
            if entries and entries[-1]['after'] != revision(old):
                entries = []
            migrated_only = upgrading and validated_previous == state
            if migrated_only:
                if entries:
                    entries[-1]['after'] = revision(payload)
            else:
                changed_log = state.get('combat_log', []) != previous.get('combat_log', [])
                label = state['combat_log'][0] if changed_log and state.get('combat_log') else 'Редактирование'
                entries.append(dict(before=old, after=revision(payload), label=label[:200]))
            history = history_path(path)
            previous_history = _save_text(history) if history.exists() else None
            atomic_text(history, json.dumps(entries[-30:], ensure_ascii=False))
        try:
            atomic_text(path, payload)
        except OSError:
            if old:
                if previous_history is None:
                    history.unlink(missing_ok=True)
                else:
                    atomic_text(history, previous_history)
            raise
    return revision(payload)


def snapshot_text(path,text,label='manual'):
    path=Path(path);folder=path.parent/'save_snapshots';folder.mkdir(exist_ok=True)
    label=label if label in ('auto','manual','before-battle','before-restore') else 'manual'
    stamp=datetime.now(timezone.utc).strftime('%Y-%m-%d_%H-%M-%S-%f')
    destination=folder/(stamp+'_'+label+'_'+uuid4().hex[:6]+'.json')
    atomic_text(destination,text);destination.chmod(0o600)
    files=sorted(folder.glob('*_'+label+'_*.json'))
    for old in files[:-30 if label=='auto' else -10]:old.unlink()
    return destination.name


def create_snapshot(path,label='manual', *, expected_revision=None):
    path=Path(path)
    with locked(path):
        content = _save_text(path)
        if expected_revision is not None and revision(content) != expected_revision:
            raise StaleState('Другой экран уже изменил игру')
        return snapshot_text(path,content,label)


def list_snapshots(path):
    return sorted((Path(path).parent/'save_snapshots').glob('*.json'),reverse=True)


def restore_snapshot(path,name,expected_revision,validator):
    path=Path(path);folder=(path.parent/'save_snapshots').resolve();source=(folder/name).resolve()
    if source.parent!=folder or source.suffix!='.json':raise ValueError('Неверный снимок')
    candidate=validator(json.loads(source.read_text(encoding='utf-8')))
    write_state(path,candidate,expected_revision,validator)
    return candidate


def history_path(path):return Path(path).with_suffix('.history.json')

def _history(path):
    p=history_path(path)
    if not p.exists():return []
    items=json.loads(p.read_text(encoding='utf-8'))
    if not isinstance(items,list):raise ValueError('Повреждена история отмены')
    return items

def undo_entries(path):
    with locked(path):
        current=_save_text(Path(path)) if Path(path).exists() else ''
        entries=_history(path)
        return entries if entries and entries[-1]['after']==revision(current) else []

def undo_state(path,expected_revision,validator):
    path=Path(path)
    with locked(path):
        old=_save_text(path)
        if revision(old)!=expected_revision:raise StaleState('Игра изменилась; обнови экран перед отменой')
        entries=_history(path)
        if not entries or entries[-1]['after']!=expected_revision:raise ValueError('Нет доступного действия для отмены')
        entry = entries.pop()
        payload = entry['before']
        restored = json.loads(payload)
        from kalista_engine import CURRENT_SCHEMA_VERSION, migrate, migrate_save

        version = json.loads(old).get("schema_version")
        if version in (33, CURRENT_SCHEMA_VERSION) and restored.get("schema_version") != version:
            candidate = migrate_save(restored)
            if version == 33:
                from kalista_characters import demote_companion

                candidate = migrate(demote_companion(candidate))
            restored = candidate
            raw_revision = revision(payload)
            payload = json.dumps(restored, ensure_ascii=False, indent=2, allow_nan=False)
            if entries and entries[-1]['after'] == raw_revision:
                entries[-1]['after'] = revision(payload)
        else:
            validator(restored)
        snapshot_text(path, old, 'before-restore')
        atomic_text(path, payload)
        atomic_text(history_path(path), json.dumps(entries, ensure_ascii=False))
        return restored, revision(payload)


def restore_backup(path, expected_revision, validator):
    """Load the rotating backup through the same versioned path as snapshots."""
    backup = Path(path).with_suffix(".json.bak")
    if backup.is_symlink():
        raise ValueError("Резервная копия является символической ссылкой")
    candidate = validator(json.loads(_save_text(backup)))
    write_state(path, candidate, expected_revision, validator)
    return candidate


def restore_migration_backup(path, expected_revision, *, target_version=None):
    """Restore the original bytes offline; the next application load upgrades them."""
    from kalista_characters import _validate_kalista_state
    from kalista_engine import migrate

    path = Path(path)
    with locked(path):
        if target_version is None:
            latest = migration_backup_path(path, 34)
            target_version = 34 if latest.exists() or latest.is_symlink() else 33
        backup = migration_backup_path(path, target_version)
        old = _save_text(path)
        if revision(old) != expected_revision:
            raise StaleState("Игра изменилась; восстановление отменено")
        if backup.is_symlink():
            raise ValueError("Резервная копия миграции является символической ссылкой")
        payload = _save_text(backup)
        source = json.loads(payload)
        version = source.get("schema_version", 5) if isinstance(source, dict) else None
        if type(version) is not int or not 5 <= version < target_version or (target_version == 34 and version != 33):
            raise ValueError("Резервная копия не содержит исходную схему")
        if version == 32:
            _validate_kalista_state(source)
        else:
            migrate(source)
        snapshot_text(path, old, "before-restore")
        atomic_text(path, payload)
        return revision(payload)
