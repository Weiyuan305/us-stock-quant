from pathlib import Path

from us_stock_quant.application.container import Container
from us_stock_quant.domain.models import DataMode
from us_stock_quant.infrastructure.sp500_provider import Sp500Provider


def test_container_wires_pinned_history_separately_from_current_listing(tmp_path: Path) -> None:
    container = Container.for_demo(tmp_path, project_root=Path(__file__).parents[3])
    try:
        provider = container.live_publication.coordinator.historical_universe_provider

        assert isinstance(provider, Sp500Provider)
        assert provider.reference_manifest.name == "sp500-source.json"
    finally:
        container.close()


def test_demo_snapshot_contains_only_synthetic_demo_membership(tmp_path: Path) -> None:
    container = Container.for_demo(tmp_path)
    try:
        container.data.ensure_demo()

        frame = container.data.read_frame("universe_history", DataMode.DEMO)
        manifest = container.data.manifest(DataMode.DEMO)

        assert not frame.empty
        assert frame["source"].eq("deterministic-demo").all()
        assert manifest["metadata"]["historical_universe_state"] == "synthetic_point_in_time"
    finally:
        container.close()
