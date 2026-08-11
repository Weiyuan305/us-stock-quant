from pathlib import Path

from us_stock_quant.application.container import Container
from us_stock_quant.domain.models import DataMode
from us_stock_quant.testing.e2e_seed import seed_e2e_live


def test_e2e_seed_creates_complete_live_product_state(tmp_path: Path) -> None:
    project_root = Path(__file__).parents[3]
    runtime = tmp_path / "e2e-runtime"

    seed_e2e_live(runtime, project_root)

    container = Container.for_demo(runtime, project_root=project_root, inline_runs=True)
    try:
        status = container.data.status(DataMode.LIVE)
        screening = container.screenings.latest(DataMode.LIVE)
        events = container.news.list_events(mode=DataMode.LIVE, limit=20)
        assert status["mode"] == "live"
        assert status["symbol_count"] == 60
        assert len(screening["rows"]) == 60
        assert len(events["items"]) == 6
        assert all("[演示]" not in item["title"] for item in events["items"])
    finally:
        container.close()
