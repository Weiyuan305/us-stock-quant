from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from us_stock_quant.api.app import create_app


@pytest.fixture(scope="session")
def api_runtime(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return tmp_path_factory.mktemp("api-runtime")


@pytest.fixture(scope="session")
def client(api_runtime: Path) -> Iterator[TestClient]:
    app = create_app(runtime_path=api_runtime, auto_seed=True, inline_runs=True)
    with TestClient(app) as test_client:
        yield test_client
