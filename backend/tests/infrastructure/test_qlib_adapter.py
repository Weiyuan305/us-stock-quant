from us_stock_quant.infrastructure.qlib_adapter import QlibAdapter


def test_default_install_runs_without_qlib() -> None:
    adapter = QlibAdapter()

    assert adapter.available() is False
    assert adapter.status()["installed"] is False
