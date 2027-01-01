"""Authentication and credential encryption helpers.

Provides:
- Argon2 password hashing/verification for a single local user
- Session secret loading (env/file) and AES-GCM key derivation
- AES-GCM encrypt/decrypt helpers that return base64 payloads
- File-backed user and credential storage under XDG config dir
"""

from __future__ import annotations

import base64
import contextlib
import json
import logging
import math
import os
import secrets
import string
import tempfile
from pathlib import Path
from typing import Any, TypeIs

from argon2 import PasswordHasher
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

log = logging.getLogger(__name__)


def _is_str_dict(val: object) -> TypeIs[dict[str, Any]]:
    return isinstance(val, dict)


def _is_object_list(val: object) -> TypeIs[list[object]]:
    return isinstance(val, list)


def _is_str_list(val: object) -> TypeIs[list[str]]:
    return _is_object_list(val) and all(isinstance(item, str) for item in val)


class EncryptionError(Exception):
    """Raised when encryption or key derivation fails."""


# Defaults and env var names
# These are environment variable *names* and not actual secrets — suppress
# Bandit's hardcoded-password detection for these constants (B105).
ENV_SESSION_SECRET = "SESSION_SECRET"  # noqa: S105
ENV_SESSION_SECRET_FILE = "SESSION_SECRET_FILE"  # noqa: S105


def _has_webui_state(directory: Path) -> bool:
    """Return True when the directory already holds a WebUI account or secrets."""
    return any((directory / name).exists() for name in ("webui_auth.json", "session_secret", "session_key"))


def get_config_dir() -> Path:
    # Detect container runtime: prefer repository `data/` when running in Docker
    def _running_in_docker() -> bool:
        # Allow explicit override via env var
        v = os.environ.get("IN_DOCKER") or os.environ.get("RUNNING_IN_CONTAINER")
        if v and v.lower() in ("1", "true", "yes"):
            return True
        # Common Docker indicator file
        with contextlib.suppress(Exception):
            if Path("/.dockerenv").exists():
                return True
        # Check cgroup for container hints
        with contextlib.suppress(Exception), Path("/proc/1/cgroup").open() as f:
            txt = f.read()
            if any(k in txt for k in ("docker", "kubepods", "containerd")):
                return True
        return False

    # Repository data dir
    repo_dir = Path(__file__).resolve().parent.parent / "data"
    # If running in Docker, prefer a per-user XDG/AppData config directory
    # so container instances write persistent secrets under the user's
    # config location (respecting XDG_CONFIG_HOME or APPDATA) instead of
    # writing into the repository tree which is often not mounted.
    if _running_in_docker():
        if os.name == "nt":
            appdata = os.environ.get("APPDATA") or str(Path.home() / "AppData" / "Roaming")
            return Path(appdata) / "upload-assistant"
        # Unix-like: prefer XDG_CONFIG_HOME if set, otherwise ~/.config
        xdg = os.environ.get("XDG_CONFIG_HOME")
        base = Path(xdg) if xdg else (Path.home() / ".config")
        # Defensive: if computed base is invalid/unwritable (e.g. Path.home() returns root
        # or the process lacks permissions), fall back to the repository data dir
        try:
            (base / "upload-assistant").mkdir(parents=True, exist_ok=True)
            return base / "upload-assistant"
        except Exception:
            return repo_dir

    # Windows: prefer roaming AppData (per-user persistent config)
    if os.name == "nt":
        appdata = os.environ.get("APPDATA") or str(Path.home() / "AppData" / "Roaming")
        return Path(appdata) / "upload-assistant"
    # Unix-like: prefer XDG_CONFIG_HOME, fall back to repo data/config or ~/.config/upload-assistant
    xdg = os.environ.get("XDG_CONFIG_HOME")
    if xdg:
        with contextlib.suppress(Exception):
            p = Path(xdg) / "upload-assistant"
            p.mkdir(parents=True, exist_ok=True)
            return p
            # Fall through to repo/data or home-based fallback
    return _unix_fallback_dir(repo_dir, _home_config_dir())


def _home_config_dir() -> Path | None:
    """Return ~/.config/upload-assistant, or None when the home directory cannot be resolved."""
    try:
        return Path.home() / ".config" / "upload-assistant"
    except RuntimeError:
        return None


def _unix_fallback_dir(repo_dir: Path, home_cfg: Path | None) -> Path:
    """Choose between the repository data/ dir and ~/.config/upload-assistant.

    Existing WebUI state wins, so an account is never left behind when
    permissions change: data/ with state, then the home dir with state, then a
    writable data/ (developer mode), then the home dir for new setups that
    cannot write to data/ (e.g. a read-only system install).
    """
    if repo_dir.exists() and _has_webui_state(repo_dir):
        return repo_dir
    if home_cfg is not None and _has_webui_state(home_cfg):
        return home_cfg
    if repo_dir.exists() and os.access(repo_dir, os.W_OK):
        return repo_dir
    if home_cfg is None:
        return repo_dir
    # Final fallback: try to create ~/.config/upload-assistant, but if that
    # fails, fall back to repo_dir to avoid attempting to write to '/.config'.
    try:
        home_cfg.mkdir(parents=True, exist_ok=True)
        return home_cfg
    except Exception:
        return repo_dir


def write_private_text(path: Path, text: str) -> None:
    """Write text to a file that only the current user can read.

    New files are created with mode 0600 so they are never briefly readable by
    other accounts on shared hosts; existing files are tightened before the new
    content is written. If an existing file cannot be tightened, the error
    propagates so new credentials are never written to a readable file.
    """
    if Path(path).exists():
        Path(path).chmod(0o600)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fobj:
        fobj.write(text)


_cached_session_secret: bytes | None = None


def load_session_secret() -> bytes:
    """Load or generate a session secret used for session signing and key derivation.

    The result is cached after the first successful call so that expensive
    filesystem checks (and log warnings for directory bind-mounts) only
    happen once per process lifetime.

    Priority:
    - `SECRET_KEY` env var (compat fallback)
    - Otherwise generate new random 64-byte secret
    """
    global _cached_session_secret
    if _cached_session_secret is not None:
        return _cached_session_secret

    result = _resolve_session_secret()
    _cached_session_secret = result
    return result


def _resolve_session_secret() -> bytes:
    """Inner helper — resolves the session secret without caching."""

    def _ensure_min_length(b: bytes) -> bytes:
        if not b or len(b) < 32:
            raise ValueError("session secret must be at least 32 bytes")
        return b

    # Priority: explicit env var
    s = os.environ.get(ENV_SESSION_SECRET)
    if s:
        return _ensure_min_length(s.encode("utf-8"))

    # Config-file path env override (explicit file path)
    f = os.environ.get(ENV_SESSION_SECRET_FILE)
    if f:
        p = Path(f)
        if not p.exists():
            log.error("SESSION_SECRET_FILE is set but file does not exist")
            raise OSError("SESSION_SECRET_FILE is set but file does not exist; check the path and permissions")

        # Docker bind-mounts create a *directory* on the host when the source
        # path does not already exist as a file.  Detect this and transparently
        # treat the directory as the parent — look for (or generate) a
        # ``session_secret`` file inside it.
        if p.is_dir():
            p = p / "session_secret"
            if not p.exists():
                log.warning(
                    "SESSION_SECRET_FILE (%s) is a directory (Docker likely "
                    "created the bind-mount target as a directory because the "
                    "host path did not exist). Auto-generating a "
                    "'session_secret' file inside it.",
                    f,
                )
                # Auto-generate just like the fallback path does
                from secrets import token_bytes

                try:
                    b = token_bytes(64)
                    write_private_text(p, b.hex())
                    log.info("Auto-generated session secret at %s", p)
                    return b
                except Exception as e:
                    log.error("failed to create session secret inside directory: %s", e)
                    raise OSError(
                        f"SESSION_SECRET_FILE points to a directory ({f}) and we could not create a session_secret file inside it; check permissions or mount a file instead"
                    ) from e
            else:
                log.debug(
                    "SESSION_SECRET_FILE (%s) is a directory; using existing file at %s",
                    f,
                    p,
                )

        try:
            txt = p.read_text(encoding="utf-8").splitlines()[0].strip()
        except Exception as e:
            log.error("failed to read SESSION_SECRET_FILE: %s", e)
            raise OSError("failed to read SESSION_SECRET_FILE; check file permissions and encoding") from e
        # Support hex-encoded and raw strings
        try:
            return _ensure_min_length(bytes.fromhex(txt))
        except Exception:
            return _ensure_min_length(txt.encode("utf-8"))

    # Compatibility fallback
    s2 = os.environ.get("SECRET_KEY")
    if s2:
        return _ensure_min_length(s2.encode("utf-8"))

    # Otherwise, persist a generated secret in the config dir so it remains
    # stable across restarts. Use 64 bytes and store as hex.
    from secrets import token_bytes

    cfg = get_config_dir()
    cfg.mkdir(parents=True, exist_ok=True)
    secret_file = cfg / "session_secret"
    if secret_file.exists():
        try:
            txt = secret_file.read_text(encoding="utf-8").splitlines()[0].strip()
            try:
                return _ensure_min_length(bytes.fromhex(txt))
            except Exception:
                return _ensure_min_length(txt.encode("utf-8"))
        except Exception:
            raise OSError("failed to read existing session_secret file; not overwriting existing secret") from None

    # Generate and persist
    try:
        b = token_bytes(64)
        write_private_text(secret_file, b.hex())
        return b
    except Exception as e:
        log.error("failed to persist session secret: %s", e)
        raise OSError("failed to persist session secret; check storage permissions and availability") from e


def derive_aes_key(session_secret: bytes) -> bytes:
    """Derive a 32-byte AES key from the session secret (first 32 bytes).

    Warning: If the session secret changes, previously encrypted credentials cannot be decrypted.
    """
    if not session_secret:
        raise ValueError("missing session secret")
    # Ensure length >=32
    b = session_secret
    if len(b) < 32:
        b = b.ljust(32, b"0")
    return b[:32]


ph = PasswordHasher()


def hash_password(password: str) -> str:
    return ph.hash(password)


def verify_password(hash: str, password: str) -> bool:
    try:
        return ph.verify(hash, password)
    except Exception:
        return False


def _get_user_file() -> Path:
    cfg = get_config_dir()
    cfg.mkdir(parents=True, exist_ok=True)
    return cfg / "webui_auth.json"


def reset_webui_auth() -> None:
    """Reset this installation's WebUI while the server is stopped."""
    account = _get_user_file()
    directory = account.parent
    sessions = directory / "sessions"
    if sessions.is_symlink() or sessions.is_junction():
        raise OSError(f"Refusing to clear a linked session directory: {sessions}")

    # CacheLib stores a flat cache. Never traverse subdirectories or remove
    # anything outside the selected WebUI directory.
    removed = 0
    if sessions.exists():
        for entry in sessions.iterdir():
            if entry.is_file():
                entry.unlink()
                removed += 1
    print(f"Cleared {removed} WebUI session file(s) from {sessions}")

    # Rotate the remember-me key *before* deleting the account. A session_key
    # also pins _unix_fallback_dir to this installation when SESSION_SECRET
    # comes from the environment and a second directory has a stale account.
    cookie_key = directory / "session_key"
    with tempfile.TemporaryDirectory(dir=directory) as tmp:
        replacement = Path(tmp) / "session_key"
        write_private_text(replacement, secrets.token_hex(32))
        replacement.replace(cookie_key)
    print(f"Rotated WebUI remember-me key at {cookie_key}")

    try:
        account.unlink()
    except FileNotFoundError:
        print(f"No WebUI account file found at {account}")
    else:
        print(f"Removed WebUI account, 2FA, recovery codes, API tokens, IP controls, failures and access-log setting from {account}")
    print("Start the WebUI and use the new console setup code to create an account.")


def _get_master_key() -> bytes:
    """Return the derived AES key used to encrypt per-field keys."""
    return derive_aes_key(load_session_secret())


def _generate_field_key() -> bytes:
    from secrets import token_bytes

    return token_bytes(32)


def _pack_field(extras: dict[str, Any] | None, field: str, plaintext: str | None) -> None:
    """Store a field under `extras['fields'][field]` with its own random key.

    Structure:
    extras['fields'][field] = {
        'enc': <encrypt_text(field_key, plaintext)>,
        'key_enc': <encrypt_text(master_key, field_key_hex)>
    }
    """
    if extras is None:
        return
    raw_fields = extras.get("fields")
    fields: dict[str, Any] = raw_fields if _is_str_dict(raw_fields) else {}
    if plaintext is None:
        fields.pop(field, None)
        extras["fields"] = fields
        return

    # Obtain master key; fail loudly if unavailable
    try:
        master = _get_master_key()
    except Exception as e:
        log.error("failed to derive master key for field '%s': %s", field, e)
        raise EncryptionError(f"failed to derive master key for field '{field}'") from e

    if not master:
        msg = f"master key is falsy when packing field '{field}'"
        log.error(msg)
        raise EncryptionError(msg)

    # Generate a random per-field key
    try:
        fk = _generate_field_key()
    except Exception as e:
        log.error("failed to generate field key for '%s': %s", field, e)
        raise EncryptionError(f"failed to generate field key for '{field}'") from e

    # Encrypt the plaintext with the field key
    try:
        enc = encrypt_text(fk, plaintext)
    except Exception as e:
        log.error("encryption failed for field '%s': %s", field, e)
        raise EncryptionError(f"encryption failed for field '{field}'") from e

    # Encrypt the field key with the master key
    try:
        key_enc = encrypt_text(master, fk.hex())
    except Exception as e:
        log.error("failed to encrypt field key for '%s': %s", field, e)
        raise EncryptionError(f"failed to encrypt field key for '{field}'") from e

    fields[field] = {"enc": enc, "key_enc": key_enc}
    extras["fields"] = fields


def _unpack_field(extras: dict[str, Any] | None, field: str) -> str | None:
    if not extras:
        return None
    raw_fields = extras.get("fields")
    fields: dict[str, Any] = raw_fields if _is_str_dict(raw_fields) else {}
    info = fields.get(field)
    if not _is_str_dict(info):
        return None
    enc = info.get("enc")
    key_enc = info.get("key_enc")
    # Try to decrypt key_enc with master key
    try:
        master = _get_master_key()
    except Exception:
        master = None

    if isinstance(key_enc, str) and key_enc and master:
        with contextlib.suppress(Exception):
            fk_hex = decrypt_text(master, key_enc)
            if fk_hex:
                fk = bytes.fromhex(fk_hex)
                return decrypt_text(fk, enc) if isinstance(enc, str) and enc else None

    return None


def create_user(username: str, password: str) -> None:
    path = _get_user_file()
    # Prevent creating a new user if one already exists. Persisted user is authoritative.
    # The file can already hold IP controls or failed sign-in records; keep those.
    existing: dict[str, Any] = {}
    if path.exists():
        try:
            loaded_existing: object = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            raise OSError("failed to read existing user file; aborting to avoid overwriting it") from None
        if not _is_str_dict(loaded_existing) or loaded_existing.get("password_hash"):
            raise ValueError("a user account already exists")
        existing = loaded_existing

    # Enforce minimum password entropy to ensure user-chosen secrets are strong.
    # Estimate entropy by character-class pool size heuristic: lowercase, uppercase,
    # digits, punctuation. This provides a conservative approximation of bits.
    def _password_entropy(pw: str) -> float:
        pool = 0
        if any(c.islower() for c in pw):
            pool += 26
        if any(c.isupper() for c in pw):
            pool += 26
        if any(c.isdigit() for c in pw):
            pool += 10
        if any(c in string.punctuation for c in pw):
            pool += len(string.punctuation)
        # If no recognized classes, fall back to unique character count
        if pool == 0:
            pool = max(1, len(set(pw)))
        return math.log2(pool) * len(pw)

    if _password_entropy(password) < 48:
        raise ValueError("password must have at least 48 bits of entropy")

    extras: dict[str, Any] = {}
    # Pack username into per-field encrypted storage. Fail loudly on error.
    _pack_field(extras, "username", username)

    key = _get_master_key()
    extras_enc = encrypt_text(key, json.dumps(extras, separators=(",", ":"), ensure_ascii=False))
    username_enc = encrypt_text(key, username)

    data: dict[str, Any] = {**existing, "username_enc": username_enc, "password_hash": hash_password(password), "extras_enc": extras_enc}
    write_private_text(path, json.dumps(data))


def load_user() -> dict[str, Any] | None:
    path = _get_user_file()
    if not path.exists():
        return None
    try:
        loaded: object = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None
    if not _is_str_dict(loaded):
        return None
    data: dict[str, Any] = loaded

    # Attempt to decrypt extras blob (contains per-field encrypted values)
    with contextlib.suppress(Exception):
        key = _get_master_key()
        extras: dict[str, Any] = {}
        extras_enc = data.get("extras_enc")
        if isinstance(extras_enc, str) and extras_enc:
            dec = decrypt_text(key, extras_enc)
            if dec:
                parsed_extras: object = json.loads(dec)
                if _is_str_dict(parsed_extras):
                    extras = parsed_extras
                    data["extras"] = extras
        # Decrypt username
        username_enc = data.get("username_enc")
        if isinstance(username_enc, str) and username_enc:
            username = decrypt_text(key, username_enc)
            if username:
                data["username"] = username
        # For backwards compatibility, if username not decrypted, try plain or unpack from extras
        if "username" not in data:
            # Try plain
            plain_username = data.get("username")
            if plain_username:
                data["username"] = plain_username
            else:
                # Try unpack from extras
                with contextlib.suppress(Exception):
                    username = _unpack_field(extras, "username")
                    if username:
                        data["username"] = username

    return data


def get_totp_secret() -> str | None:
    u = load_user()
    if not u:
        return None
    raw_extras = u.get("extras")
    extras: dict[str, Any] = raw_extras if _is_str_dict(raw_extras) else {}
    # Use per-field unpack
    val = _unpack_field(extras, "totp_secret")
    if val is not None:
        return val
    # Backwards compat: older code may have totp_secret in extras dict directly
    legacy_val = extras.get("totp_secret")
    return legacy_val if isinstance(legacy_val, str) else None


def set_totp_secret(secret: str | None) -> None:
    # Read raw file, update extras, re-encrypt
    path = _get_user_file()
    raw: dict[str, Any] = {}
    if path.exists():
        try:
            loaded_raw: object = json.loads(path.read_text(encoding="utf-8"))
            if _is_str_dict(loaded_raw):
                raw = loaded_raw
        except Exception:
            raise OSError("failed to read existing user file; aborting to avoid overwriting encrypted data") from None
    extras: dict[str, Any] = {}
    extras_enc = raw.get("extras_enc")
    if isinstance(extras_enc, str) and extras_enc:
        # If an encrypted extras blob exists, require successful decryption
        key = _get_master_key()
        dec = decrypt_text(key, extras_enc)
        if not dec:
            raise EncryptionError("failed to decrypt existing extras_enc; aborting write to preserve data")
        parsed_extras: object = json.loads(dec)
        if _is_str_dict(parsed_extras):
            extras = parsed_extras

    # Pack/unpack with per-field keys
    # Pack/unpack with per-field keys; let encryption errors propagate
    _pack_field(extras, "totp_secret", secret)

    key = _get_master_key()
    raw["extras_enc"] = encrypt_text(key, json.dumps(extras, separators=(",", ":"), ensure_ascii=False))
    write_private_text(path, json.dumps(raw))


def get_recovery_hashes() -> list[str]:
    u = load_user()
    if not u:
        return []
    raw_extras = u.get("extras")
    extras: dict[str, Any] = raw_extras if _is_str_dict(raw_extras) else {}
    val = _unpack_field(extras, "recovery_hashes")
    if val is not None:
        with contextlib.suppress(Exception):
            parsed: object = json.loads(val)
            if _is_str_list(parsed):
                return parsed
    # Backwards compat
    legacy_hashes = extras.get("recovery_hashes")
    return legacy_hashes if _is_str_list(legacy_hashes) else []


def set_recovery_hashes(hashes: list[str]) -> None:
    path = _get_user_file()
    raw: dict[str, Any] = {}
    if path.exists():
        try:
            loaded_raw: object = json.loads(path.read_text(encoding="utf-8"))
            if _is_str_dict(loaded_raw):
                raw = loaded_raw
        except Exception:
            raise OSError("failed to read existing user file; aborting to avoid overwriting encrypted data") from None
    extras: dict[str, Any] = {}
    extras_enc = raw.get("extras_enc")
    if isinstance(extras_enc, str) and extras_enc:
        # If an encrypted extras blob exists, require successful decryption
        key = derive_aes_key(load_session_secret())
        dec = decrypt_text(key, extras_enc)
        if not dec:
            raise EncryptionError("failed to decrypt existing extras_enc; aborting write to preserve data")
        parsed_extras: object = json.loads(dec)
        if _is_str_dict(parsed_extras):
            extras = parsed_extras

    _pack_field(extras, "recovery_hashes", json.dumps(hashes, separators=(",", ":"), ensure_ascii=False))

    key = _get_master_key()
    raw["extras_enc"] = encrypt_text(key, json.dumps(extras, separators=(",", ":"), ensure_ascii=False))
    write_private_text(path, json.dumps(raw))


def set_twofa_state(secret: str | None, recovery_hashes: list[str]) -> None:
    path = _get_user_file()
    raw: dict[str, Any] = {}
    if path.exists():
        try:
            loaded_raw: object = json.loads(path.read_text(encoding="utf-8"))
            if _is_str_dict(loaded_raw):
                raw = loaded_raw
        except Exception:
            raise OSError("failed to read existing user file; aborting to avoid overwriting encrypted data") from None

    extras: dict[str, Any] = {}
    extras_enc = raw.get("extras_enc")
    if isinstance(extras_enc, str) and extras_enc:
        key = _get_master_key()
        dec = decrypt_text(key, extras_enc)
        if not dec:
            raise EncryptionError("failed to decrypt existing extras_enc; aborting write to preserve data")
        parsed_extras: object = json.loads(dec)
        if _is_str_dict(parsed_extras):
            extras = parsed_extras

    _pack_field(extras, "totp_secret", secret)
    _pack_field(extras, "recovery_hashes", json.dumps(recovery_hashes, separators=(",", ":"), ensure_ascii=False))

    key = _get_master_key()
    raw["extras_enc"] = encrypt_text(key, json.dumps(extras, separators=(",", ":"), ensure_ascii=False))
    write_private_text(path, json.dumps(raw))


def get_api_tokens() -> dict[str, Any]:
    u = load_user()
    if not u:
        return {}
    raw_extras = u.get("extras")
    extras: dict[str, Any] = raw_extras if _is_str_dict(raw_extras) else {}
    val = _unpack_field(extras, "api_tokens")
    if val is not None:
        with contextlib.suppress(Exception):
            parsed: object = json.loads(val)
            if _is_str_dict(parsed):
                return parsed
    legacy_tokens = extras.get("api_tokens")
    return legacy_tokens if _is_str_dict(legacy_tokens) else {}


def set_api_tokens(store: dict[str, Any]) -> None:
    path = _get_user_file()
    raw: dict[str, Any] = {}
    if path.exists():
        try:
            loaded_raw: object = json.loads(path.read_text(encoding="utf-8"))
            if _is_str_dict(loaded_raw):
                raw = loaded_raw
        except Exception:
            raise OSError("failed to read existing user file; aborting to avoid overwriting encrypted data") from None
    extras: dict[str, Any] = {}
    extras_enc = raw.get("extras_enc")
    if isinstance(extras_enc, str) and extras_enc:
        # If an encrypted extras blob exists, require successful decryption
        key = derive_aes_key(load_session_secret())
        dec = decrypt_text(key, extras_enc)
        if not dec:
            raise EncryptionError("failed to decrypt existing extras_enc; aborting write to preserve data")
        parsed_extras: object = json.loads(dec)
        if _is_str_dict(parsed_extras):
            extras = parsed_extras

    _pack_field(extras, "api_tokens", json.dumps(store, separators=(",", ":"), ensure_ascii=False))

    key = _get_master_key()
    raw["extras_enc"] = encrypt_text(key, json.dumps(extras, separators=(",", ":"), ensure_ascii=False))
    write_private_text(path, json.dumps(raw))


def verify_user(username: str, password: str) -> bool:
    u = load_user()
    if not u:
        return False
    # If the stored username could not be decrypted, treat as mismatch.
    stored_username = u.get("username")
    if stored_username is None or stored_username != username:
        return False
    password_hash = u.get("password_hash")
    return verify_password(password_hash if isinstance(password_hash, str) else "", password)


def encrypt_bytes(aes_key: bytes, plaintext: bytes) -> str:
    """Encrypt bytes with AES-GCM and return base64 payload (nonce + ciphertext + tag)."""
    aes = AESGCM(aes_key)
    # 12-byte nonce
    from secrets import token_bytes

    nonce = token_bytes(12)
    ct = aes.encrypt(nonce, plaintext, None)
    payload = nonce + ct
    return base64.b64encode(payload).decode("utf-8")


def decrypt_bytes(aes_key: bytes, payload_b64: str) -> bytes | None:
    try:
        aes = AESGCM(aes_key)
        payload = base64.b64decode(payload_b64)
        nonce = payload[:12]
        ct = payload[12:]
        return aes.decrypt(nonce, ct, None)
    except Exception:
        return None


def encrypt_text(aes_key: bytes, text: str) -> str:
    return encrypt_bytes(aes_key, text.encode("utf-8"))


def decrypt_text(aes_key: bytes, payload_b64: str) -> str | None:
    b = decrypt_bytes(aes_key, payload_b64)
    if b is None:
        return None
    try:
        return b.decode("utf-8")
    except Exception:
        return None
