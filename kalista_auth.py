"""Host-side credentials and campaign assignment checks."""
import hashlib
import hmac
import re
from dataclasses import dataclass
from secrets import token_bytes

from kalista_characters import character_bindings, character_controller

SESSION_IDENTITY = "_identity"


@dataclass(frozen=True)
class Identity:
    role: str
    controller_id: str


def password_key(password, salt):
    return hashlib.scrypt(password.encode(), salt=salt, n=2**16, r=8, p=2,
                          dklen=32, maxmem=128 * 1024**2)


def accounts(config):
    result = {}
    for role, label in (("gm", "Ведущий"), ("player", "Игрок · Шеогарат")):
        password = config.get(role + "_password")
        if password:
            if not isinstance(password, str):
                raise ValueError("Некорректный старый ключ доступа")
            result[label] = (Identity(role, role), password)
    if "Ведущий" not in result:
        raise ValueError("Не настроен ключ ведущего")
    records = config.get("players", [])
    if not isinstance(records, (list, tuple)):
        raise ValueError("Некорректный список игроков")
    used = {"gm", "player"}
    salts = set()
    for row in records:
        if not isinstance(row, dict) or row.keys() != {"id", "salt", "hash"}:
            raise ValueError("Некорректная запись игрока")
        ident = row["id"]
        if not isinstance(ident, str) or not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,63}", ident) or ident in used:
            raise ValueError("Некорректный или повторяющийся ID игрока")
        try:
            salt, key = bytes.fromhex(row["salt"]), bytes.fromhex(row["hash"])
        except (ValueError, TypeError):
            raise ValueError("Некорректный хеш игрока") from None
        if len(salt) != 16 or len(key) != 32 or salt in salts:
            raise ValueError("Некорректный хеш игрока")
        used.add(ident)
        salts.add(salt)
        result["Игрок · " + ident] = (Identity("player", ident), (salt, key))
    return result


def authenticate(registry, login, password):
    if not isinstance(password, str) or len(password.encode()) > 1024 or login not in registry:
        return None
    identity, secret = registry[login]
    if isinstance(secret, str):
        valid = hmac.compare_digest(password.encode(), secret.encode())
    else:
        salt, key = secret
        valid = hmac.compare_digest(password_key(password, salt), key)
    return identity if valid else None


def session_identity(state):
    identity = state.get(SESSION_IDENTITY)
    if not isinstance(identity, Identity):
        raise ValueError("Нужен вход в программу")
    return identity


def require_character(data, identity, character_id):
    if character_id not in character_bindings(data).values():
        raise ValueError("Персонаж не зарегистрирован")
    if identity.role == "gm":
        return
    if identity.role != "player" or character_controller(data, character_id) != {
        "role": "player", "id": identity.controller_id,
    }:
        raise ValueError("Персонаж назначен другому контроллеру")


def controlled_tokens(data, identity):
    return {token: key for token, key in character_bindings(data).items()
            if character_controller(data, key) == {"role": identity.role, "id": identity.controller_id}}


def reassign_character(data, identity, character_id, role, controller_id):
    from kalista_characters import assign_controller

    if identity.role != "gm":
        raise ValueError("Назначение контроллеров доступно ведущему")
    assign_controller(data, character_id, role, controller_id)


if __name__ == "__main__":
    from argparse import ArgumentParser
    from getpass import getpass

    parser = ArgumentParser()
    parser.add_argument("id")
    args = parser.parse_args()
    if not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,63}", args.id) or args.id in {"gm", "player"}:
        parser.error("Некорректный ID игрока")
    password = getpass("Пароль игрока: ")
    if not 12 <= len(password) or len(password.encode()) > 1024 or password != getpass("Повторите пароль: "):
        parser.error("Пароли должны совпадать и содержать не менее 12 символов")
    salt = token_bytes(16)
    print(f'[[access.players]]\nid = "{args.id}"\nsalt = "{salt.hex()}"\nhash = "{password_key(password, salt).hex()}"')
