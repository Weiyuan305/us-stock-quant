import json
from pathlib import Path

from us_stock_quant.cli import main


def _run(runtime: Path, capsys) -> dict[str, str]:  # type: ignore[no-untyped-def]
    assert main(["--runtime", str(runtime), "seed-demo"]) == 0
    seeded = json.loads(capsys.readouterr().out)
    assert main(["--runtime", str(runtime), "screen", "--mode", "demo"]) == 0
    screening = json.loads(capsys.readouterr().out)
    assert main(["--runtime", str(runtime), "backtest", "--mode", "demo"]) == 0
    backtest = json.loads(capsys.readouterr().out)
    return {
        "snapshot_id": seeded["snapshot_id"],
        "screening_id": screening["screening_id"],
        "backtest_id": backtest["backtest_id"],
    }


def test_cli_demo_workflow_is_reproducible(tmp_path: Path, capsys) -> None:  # type: ignore[no-untyped-def]
    first = _run(tmp_path / "first", capsys)
    second = _run(tmp_path / "second", capsys)

    assert first == second
