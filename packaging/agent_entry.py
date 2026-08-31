from __future__ import annotations

import sys

from us_stock_quant.desktop.agent_entrypoint import self_test


def main() -> int:
    if sys.argv[1:] == ["--self-test"]:
        return self_test()
    from us_stock_quant.cli import main as cli_main

    return cli_main()


raise SystemExit(main())
