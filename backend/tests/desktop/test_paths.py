from pathlib import Path

from us_stock_quant.desktop.paths import DesktopPaths


def test_desktop_paths_are_rooted_in_the_mac_user_library(tmp_path: Path) -> None:
    paths = DesktopPaths.for_home(tmp_path)

    assert paths.runtime == tmp_path / "Library/Application Support/Northstar"
    assert paths.database == paths.runtime / "quant.sqlite3"
    assert paths.snapshots == paths.runtime / "snapshots"
    assert paths.reports == paths.runtime / "reports"
    assert paths.backups == paths.runtime / "backups"
    assert paths.logs == tmp_path / "Library/Logs/Northstar"


def test_desktop_paths_create_private_directories(tmp_path: Path) -> None:
    paths = DesktopPaths.for_home(tmp_path)

    paths.ensure()

    for directory in (
        paths.runtime,
        paths.snapshots,
        paths.reports,
        paths.backups,
        paths.logs,
    ):
        assert directory.is_dir()
        assert directory.stat().st_mode & 0o777 == 0o700
