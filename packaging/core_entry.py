from __future__ import annotations

import json
import sys


def main() -> int:
    if sys.argv[1:] == ["--self-test"]:
        from us_stock_quant.infrastructure.database import Database  # noqa: F401

        print(
            json.dumps(
                {"event": "self_test_ok", "component": "core"}, separators=(",", ":")
            )
        )
        return 0
    from us_stock_quant.cli import main as cli_main

    return cli_main()


raise SystemExit(main())
