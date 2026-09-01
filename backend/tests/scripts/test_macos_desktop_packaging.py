import json
import struct
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parents[3]


def _png_size(path: Path) -> tuple[int, int]:
    payload = path.read_bytes()
    assert payload[:8] == b"\x89PNG\r\n\x1a\n"
    return struct.unpack(">II", payload[16:24])


def test_tauri_dmg_layout_matches_approved_design() -> None:
    config = json.loads(
        (PROJECT_ROOT / "frontend/src-tauri/tauri.conf.json").read_text()
    )
    macos = config["bundle"]["macOS"]
    assert macos["signingIdentity"] == "-"
    assert macos["hardenedRuntime"] is False
    assert macos["dmg"] == {
        "background": "dmg/background.png",
        "windowSize": {"width": 680, "height": 420},
        "appPosition": {"x": 180, "y": 260},
        "applicationFolderPosition": {"x": 500, "y": 260},
    }


def test_dmg_background_is_release_sized_and_has_editable_source() -> None:
    svg = PROJECT_ROOT / "frontend/src-tauri/dmg/background.svg"
    png = PROJECT_ROOT / "frontend/src-tauri/dmg/background.png"
    assert svg.is_file()
    assert "投资研究，从这里开始" in svg.read_text()
    assert "将 Northstar 拖到“应用程序”文件夹" in svg.read_text()
    assert _png_size(png) == (680, 420)
