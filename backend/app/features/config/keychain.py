"""Resolve `keychain:<service>` references to secrets inside the app process (rule 12)."""

import re
import subprocess
from collections.abc import Mapping
from typing import Protocol

REF_PREFIX = "keychain:"
_SERVICE_RE = re.compile(r"^[A-Za-z0-9._-]{1,128}$")
_SECURITY = "/usr/bin/security"


class SecretNotFoundError(Exception):
    """The secret could not be read. The message names the service only."""


class SecretResolver(Protocol):
    def resolve(self, service: str) -> str: ...


def is_ref(value: str) -> bool:
    return value.startswith(REF_PREFIX)


class KeychainResolver:
    def __init__(self, timeout_s: float = 5.0) -> None:
        self._timeout_s = timeout_s

    def resolve(self, service: str) -> str:
        if not _SERVICE_RE.fullmatch(service) or service.startswith("-"):
            raise ValueError("invalid keychain service name")
        argv = [_SECURITY, "find-generic-password", "-s", service, "-w"]
        try:
            # List argv, no shell, fixed absolute binary, service name validated above.
            result = subprocess.run(  # noqa: S603
                argv, capture_output=True, text=True, timeout=self._timeout_s, check=False
            )
        except (subprocess.TimeoutExpired, OSError) as exc:
            raise SecretNotFoundError(f"keychain lookup failed for service {service}") from exc
        if result.returncode != 0:
            raise SecretNotFoundError(f"keychain item not found for service {service}")
        secret = result.stdout.strip()
        if not secret:
            raise SecretNotFoundError(f"keychain item is empty for service {service}")
        return secret


class DictResolver:
    def __init__(self, values: Mapping[str, str]) -> None:
        self._values = dict(values)

    def resolve(self, service: str) -> str:
        try:
            return self._values[service]
        except KeyError:
            raise SecretNotFoundError(f"no secret for service {service}") from None
