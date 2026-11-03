"""Single-purpose macOS Keychain access for FFIEC PWS REST tokens."""

from __future__ import annotations

from typing import Protocol

_SERVICE = "com.northstar.desktop.provider"
_ACCOUNT = "ffiec_pws.token"


class FfiecTokenStore(Protocol):
    def get(self) -> str | None: ...

    def put(self, token: str) -> None: ...

    def delete(self) -> None: ...


class MacFfiecTokenStore:
    """Use the same Keychain item as Northstar's Tauri secret store."""

    def get(self) -> str | None:
        import keyring

        return keyring.get_password(_SERVICE, _ACCOUNT)

    def put(self, token: str) -> None:
        if not token.strip() or len(token.encode("utf-8")) > 16 * 1024:
            raise ValueError("FFIEC token is invalid")
        import keyring

        keyring.set_password(_SERVICE, _ACCOUNT, token)

    def delete(self) -> None:
        import keyring
        from keyring.errors import PasswordDeleteError

        try:
            keyring.delete_password(_SERVICE, _ACCOUNT)
        except PasswordDeleteError:
            if self.get() is not None:
                raise


__all__ = ["FfiecTokenStore", "MacFfiecTokenStore"]
