from __future__ import annotations

import importlib.util
from typing import Any


class QlibAdapter:
    def available(self) -> bool:
        return importlib.util.find_spec("qlib") is not None

    def status(self) -> dict[str, Any]:
        installed = self.available()
        return {
            "installed": installed,
            "required_for_core": False,
            "message": "Qlib is available for optional research adapters."
            if installed
            else "Core screening and backtesting run without Qlib.",
        }

    def initialize(self, provider_uri: str) -> None:
        if not self.available():
            raise RuntimeError("Qlib is not installed; install the optional 'qlib' extra")
        import qlib  # type: ignore[import-not-found]

        qlib.init(provider_uri=provider_uri)
