import fcntl
import hashlib
import json
import os
import secrets
import tempfile
from pathlib import Path


PASSWORD_SCRYPT = {"n": 2**14, "r": 8, "p": 1, "dklen": 32, "maxmem": 64 * 1024 * 1024}


def credentials_path():
    configured_path = os.environ.get("LITTLELENS_USERS_FILE")
    if configured_path:
        return Path(configured_path).expanduser().resolve()
    if os.environ.get("VERCEL"):
        return Path("/tmp/littlelens-users.json")
    return Path.home() / ".local" / "share" / "littlelens" / "users.json"


def hash_password(password, salt):
    return hashlib.scrypt(password.encode("utf-8"), salt=salt, **PASSWORD_SCRYPT)


def placeholder_salt():
    return bytes(16)


def placeholder_hash():
    return bytes(PASSWORD_SCRYPT["dklen"])


def is_placeholder_credential(salt, password_hash):
    return bytes(salt) == placeholder_salt() and bytes(password_hash) == placeholder_hash()


def new_password_material(password):
    salt = secrets.token_bytes(16)
    return salt, hash_password(password, salt)


def load_users(path):
    if not path.exists():
        return []
    with path.open(encoding="utf-8") as credentials_file:
        data = json.load(credentials_file)
    users = data.get("users") if isinstance(data, dict) else None
    if not isinstance(users, list):
        raise ValueError("The account file has an invalid format.")
    for user in users:
        if (
            not isinstance(user, dict)
            or not isinstance(user.get("id"), int)
            or not isinstance(user.get("username"), str)
            or not isinstance(user.get("email"), str)
            or not isinstance(user.get("salt"), str)
            or not isinstance(user.get("password_hash"), str)
        ):
            raise ValueError("The account file has an invalid format.")
        try:
            salt = bytes.fromhex(user["salt"])
            password_hash = bytes.fromhex(user["password_hash"])
        except ValueError as error:
            raise ValueError("The account file has an invalid format.") from error
        if len(salt) != 16 or len(password_hash) != PASSWORD_SCRYPT["dklen"]:
            raise ValueError("The account file has an invalid format.")
    return users


def find_user(username):
    path = credentials_path()
    lock_path = path.with_suffix(path.suffix + ".lock")
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with lock_path.open("a", encoding="utf-8") as lock_file:
        os.chmod(lock_path, 0o600)
        fcntl.flock(lock_file, fcntl.LOCK_SH)
        users = load_users(path)
    return next(
        (user for user in users if user["username"].casefold() == username.casefold()),
        None,
    )


def save_user(user):
    path = credentials_path()
    lock_path = path.with_suffix(path.suffix + ".lock")
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with lock_path.open("a", encoding="utf-8") as lock_file:
        os.chmod(lock_path, 0o600)
        fcntl.flock(lock_file, fcntl.LOCK_EX)
        users = load_users(path)
        if any(
            existing["username"].casefold() == user["username"].casefold()
            or existing["email"].casefold() == user["email"].casefold()
            for existing in users
        ):
            raise FileExistsError("That username or email is already registered.")
        users.append(user)
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=path.parent,
            prefix=f".{path.name}.",
            delete=False,
        ) as temporary:
            temporary_path = Path(temporary.name)
            try:
                json.dump({"users": users}, temporary, ensure_ascii=False, indent=2)
                temporary.write("\n")
            except Exception:
                temporary_path.unlink(missing_ok=True)
                raise
        temporary_path.chmod(0o600)
        temporary_path.replace(path)


def new_user_record(user_id, username, email, password):
    salt = secrets.token_bytes(16)
    return {
        "id": user_id,
        "username": username,
        "email": email,
        "salt": salt.hex(),
        "password_hash": hash_password(password, salt).hex(),
    }
