from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path


def test_preflight_builds_the_native_graph_and_outputs_only_safe_configuration(
    tmp_path: Path,
) -> None:
    vendor = tmp_path / "vendor"
    package = vendor / "tradingagents"
    graph_package = package / "graph"
    graph_package.mkdir(parents=True)
    (package / "__init__.py").write_text("", encoding="utf-8")
    (graph_package / "__init__.py").write_text("", encoding="utf-8")
    (package / "default_config.py").write_text(
        "DEFAULT_CONFIG = {"
        "'llm_provider': 'openai_compatible', "
        "'quick_think_llm': 'quick/model', "
        "'deep_think_llm': 'deep/model', "
        "'backend_url': 'https://private.example/v1'"
        "}\n",
        encoding="utf-8",
    )
    (graph_package / "trading_graph.py").write_text(
        "from pathlib import Path\n"
        "class TradingAgentsGraph:\n"
        "    def __init__(self, selected_analysts, debug, config):\n"
        "        assert selected_analysts == ['market']\n"
        "        assert debug is False\n"
        "        root = Path(config['results_dir']).parent\n"
        "        assert Path(config['data_cache_dir']).parent == root\n"
        "        assert Path(config['memory_log_path']).parent.parent == root\n",
        encoding="utf-8",
    )
    script = Path(__file__).parents[2] / "scripts" / "tradingagents_preflight.py"
    environment = os.environ.copy()
    environment["OPENAI_COMPATIBLE_API_KEY"] = "test-key-must-not-survive"

    result = subprocess.run(
        [sys.executable, str(script), "--vendor-root", str(vendor)],
        capture_output=True,
        text=True,
        check=False,
        env=environment,
    )

    assert result.returncode == 0
    assert result.stderr == ""
    assert result.stdout.startswith("NORTHSTAR_TRADINGAGENTS_PREFLIGHT=")
    payload = json.loads(result.stdout.split("=", 1)[1])
    assert payload == {
        "provider": "openai_compatible",
        "quick_model": "quick/model",
        "deep_model": "deep/model",
    }
    assert "test-key-must-not-survive" not in result.stdout
    assert "private.example" not in result.stdout
