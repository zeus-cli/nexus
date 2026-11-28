
"""Persistence layer for suspended cognitive tasks with security hardening."""

from __future__ import annotations

import base64
import hashlib
import json
import os
import secrets
import stat
import time
from pathlib import Path
from typing import Any

from .privatefs import ensure_private_directory

DEFAULT_TASKS_DIR = Path("data") / "tasks"


def _looks_like_encrypted_payload(raw: str) -> bool:
    """Identifies opaque base64 ciphertext when the decryption key is absent."""
    candidate = raw.strip()
    if not candidate:
        return False
    try:
        decoded = base64.b64decode(candidate, altchars=b"-_", validate=True)
    except (ValueError, base64.binascii.Error):
        return False
    return len(decoded) >= 16


class _TaskCrypto:
    """Criptografia opcional para estados de tarefa suspensa.

    Quando nenhuma chave é fornecida, os dados são gravados em texto claro
    (compatível com versões anteriores). Com chave, Fernet é obrigatório:
    nunca rebaixa para uma cifra sem autenticação.
    """

    def __init__(self, key: str | None = None) -> None:
        # Uma chave vazia é tratada como ausência de criptografia por
        # compatibilidade com chamadores de versões anteriores.
        self._key = key or None
        self._fernet = None
        if self._key is not None:
            try:
                from cryptography.fernet import Fernet
            except ImportError as exc:
                raise RuntimeError(
                    "cryptography é obrigatório para persistir tarefas cifradas"
                ) from exc
            derived = hashlib.sha256(self._key.encode()).digest()
            self._fernet = Fernet(base64.urlsafe_b64encode(derived))

    def encrypt(self, data: str) -> str:
        if self._fernet is not None:
            return self._fernet.encrypt(data.encode()).decode()
        return data

    def decrypt(self, data: str) -> str:
        if self._fernet is not None:
            try:
                return self._fernet.decrypt(data.encode()).decode()
            except Exception as exc:  # falha de cripto vira estado inválido
                raise ValueError("falha ao decifrar estado da tarefa") from exc
        return data


def load_or_create_task_key(path: str | Path) -> str:
    """Lê ou cria uma chave local aleatória, protegida por permissões 0600."""
    key_path = Path(path)
    ensure_private_directory(key_path.parent)
    read_flags = os.O_RDONLY | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NOFOLLOW", 0)
    try:
        descriptor = os.open(key_path, read_flags)
    except FileNotFoundError:
        key = secrets.token_urlsafe(32)
        write_flags = (
            os.O_WRONLY | os.O_CREAT | os.O_EXCL
            | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NOFOLLOW", 0)
        )
        try:
            descriptor = os.open(key_path, write_flags, 0o600)
        except FileExistsError:
            return load_or_create_task_key(key_path)
        try:
            payload = memoryview(f"{key}\n".encode("ascii"))
            while payload:
                written = os.write(descriptor, payload)
                payload = payload[written:]
            os.fsync(descriptor)
        finally:
            os.close(descriptor)
        return key

    try:
        metadata = os.fstat(descriptor)
        if not stat.S_ISREG(metadata.st_mode):
            raise PermissionError(f"a chave de tarefas deve ser arquivo regular: {key_path}")
        if metadata.st_nlink != 1:
            raise PermissionError(f"a chave de tarefas não pode ter hard links: {key_path}")
        os.fchmod(descriptor, 0o600)
        raw = os.read(descriptor, 4096).decode("ascii").strip()
    finally:
        os.close(descriptor)
    if not raw:
        raise ValueError(f"a chave de tarefas está vazia: {key_path}")
    return raw


class TaskStore:
    """Stores and retrieves state of suspended tasks with integrity and permission checks."""

    def __init__(
        self,
        store_dir: str | Path = DEFAULT_TASKS_DIR,
        *,
        encryption_key: str | None = None,
    ):
        self._store_dir = Path(store_dir)
        self._crypto = _TaskCrypto(encryption_key)
        self._ensure_secure_dir()

    def _ensure_secure_dir(self) -> None:
        """Ensures the storage directory exists with restricted permissions (0700)."""
        ensure_private_directory(self._store_dir)

    def _calculate_checksum(self, data: str) -> str:
        """Calculates SHA-256 checksum of the data string."""
        return hashlib.sha256(data.encode()).hexdigest()

    def save_task(self, task_id: str, state: dict[str, Any]) -> None:
        """Saves task state atomically with checksum and restricted permissions."""
        if not task_id.isalnum():
            raise ValueError("Invalid task_id: must be alphanumeric")

        path = self._store_dir / f"{task_id}.json"
        temp_path = path.with_suffix(".tmp")

        data_str = json.dumps(state, indent=2, sort_keys=True)
        wrapped = {
            "checksum": self._calculate_checksum(data_str),
            "data": state,
            "encrypted": self._crypto._key is not None,
        }

        payload = json.dumps(wrapped, indent=2)
        if self._crypto._key is not None:
            payload = self._crypto.encrypt(payload)

        flags = (
            os.O_WRONLY
            | os.O_CREAT
            | os.O_TRUNC
            | getattr(os, "O_CLOEXEC", 0)
            | getattr(os, "O_NOFOLLOW", 0)
        )
        fd = os.open(temp_path, flags, 0o600)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(payload)
                handle.flush()
                os.fsync(handle.fileno())
        finally:
            # ``os.fdopen`` fecha o descritor; este chmod cobre um eventual
            # arquivo temporário pré-existente com permissões mais amplas.
            os.chmod(temp_path, 0o600)
        temp_path.replace(path)

    def _quarantine(self, path: Path) -> None:
        """Preserva um arquivo ilegível em vez de apagá-lo silenciosamente."""
        try:
            target = path.with_name(f"{path.name}.corrupt-{time.time_ns()}")
            path.replace(target)
            os.chmod(target, 0o600)
        except OSError:
            # Corrida com outro processo ou disco somente leitura: o importante
            # é nunca transformar uma falha de leitura em perda definitiva.
            pass

    def load_task(self, task_id: str) -> dict[str, Any] | None:
        """Loads task state and verifies integrity checksum."""
        if not task_id.isalnum():
            return None

        path = self._store_dir / f"{task_id}.json"
        if not path.exists():
            return None

        try:
            raw = path.read_text(encoding="utf-8")
        except OSError:
            return None

        if self._crypto._key is not None:
            try:
                raw = self._crypto.decrypt(raw)
            except (ValueError, UnicodeDecodeError):
                # Wrapper legado explicitamente marcado como plaintext pode
                # ser lido e cifrado na próxima gravação. Qualquer outra falha
                # pode indicar chave errada/ciphertext: preserve o arquivo.
                try:
                    legacy = json.loads(raw)
                except (json.JSONDecodeError, UnicodeDecodeError):
                    return None
                if not isinstance(legacy, dict) or legacy.get("encrypted") is not False:
                    return None

        try:
            wrapped = json.loads(raw)
        except (json.JSONDecodeError, UnicodeDecodeError):
            # Without a key, invalid JSON may be recoverable ciphertext.
            if not (
                self._crypto._key is None and _looks_like_encrypted_payload(raw)
            ):
                self._quarantine(path)
            return None
        if not isinstance(wrapped, dict):
            self._quarantine(path)
            return None

        if wrapped.get("encrypted", False) and self._crypto._key is None:
            # Configuração sem chave: o conteúdo pode estar íntegro, apenas
            # ilegível neste processo. Não destrua o estado.
            return None

        try:
            data = wrapped["data"]
            checksum = wrapped["checksum"]
            data_str = json.dumps(data, indent=2, sort_keys=True)
        except (KeyError, TypeError, ValueError):
            self._quarantine(path)
            return None
        if not isinstance(data, dict) or not isinstance(checksum, str):
            self._quarantine(path)
            return None
        if self._calculate_checksum(data_str) != checksum:
            self._quarantine(path)
            return None
        return data

    def delete_task(self, task_id: str) -> None:
        if not task_id.isalnum():
            return
        path = self._store_dir / f"{task_id}.json"
        path.unlink(missing_ok=True)

    def list_suspended(self) -> list[str]:
        """Lists all currently suspended tasks."""
        return [p.stem for p in self._store_dir.glob("*.json")]

    def cleanup(self, retention_days: int = 7) -> int:
        """Purges stale task states based on file age."""
        now = time.time()
        count = 0
        for path in self._store_dir.glob("*.json"):
            try:
                stale = now - path.stat().st_mtime > (retention_days * 86400)
            except OSError:
                continue
            if stale:
                try:
                    path.unlink()
                except OSError:
                    continue
                count += 1
        return count
