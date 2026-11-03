import json
import runpy
import struct
import xml.etree.ElementTree as ET
from pathlib import Path

from us_stock_quant.domain.provider_configuration import provider_registry

PROJECT_ROOT = Path(__file__).resolve().parents[3]


def _png_size(path: Path) -> tuple[int, int]:
    payload = path.read_bytes()
    assert payload[:8] == b"\x89PNG\r\n\x1a\n"
    return struct.unpack(">II", payload[16:24])


def test_tauri_dmg_layout_matches_approved_design() -> None:
    config = json.loads((PROJECT_ROOT / "frontend/src-tauri/tauri.conf.json").read_text())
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


def test_dmg_background_preserves_contrast_under_finder_labels() -> None:
    svg = PROJECT_ROOT / "frontend/src-tauri/dmg/background.svg"
    namespace = {"svg": "http://www.w3.org/2000/svg"}
    root = ET.parse(svg).getroot()
    plates = root.find("svg:g[@id='finder-label-plates']", namespace)
    assert plates is not None
    assert [rect.attrib for rect in plates.findall("svg:rect", namespace)] == [
        {
            "x": "118",
            "y": "330",
            "width": "124",
            "height": "36",
            "rx": "18",
            "fill": "#E8F1FC",
            "fill-opacity": "0.88",
        },
        {
            "x": "428",
            "y": "330",
            "width": "144",
            "height": "36",
            "rx": "18",
            "fill": "#E8F1FC",
            "fill-opacity": "0.88",
        },
    ]


def test_release_build_uses_headless_dmgbuild_for_finder_layout() -> None:
    script = (PROJECT_ROOT / "scripts/build-macos-desktop.sh").read_text()
    pyproject = (PROJECT_ROOT / "backend/pyproject.toml").read_text()

    assert 'desktop = ["dmgbuild==1.6.7", "pyinstaller>=6.22,<7"]' in pyproject
    assert '"$desktop_python" -m dmgbuild' in script
    assert "npx tauri bundle --bundles dmg" not in script
    assert "hdiutil create" not in script
    assert "-srcfolder" not in script


def test_dmgbuild_settings_match_approved_design() -> None:
    app = "/tmp/Northstar.app"
    background = "/tmp/background.png"
    volume_icon = "/tmp/icon.icns"
    settings = runpy.run_path(
        PROJECT_ROOT / "packaging/northstar-dmg-settings.py",
        init_globals={
            "defines": {
                "app": app,
                "background": background,
                "volume_icon": volume_icon,
            }
        },
    )

    assert settings["files"] == [(app, "Northstar.app")]
    assert settings["symlinks"] == {"Applications": "/Applications"}
    assert "hide_extensions" not in settings
    assert settings["background"] == background
    assert settings["icon"] == volume_icon
    assert settings["window_rect"][1] == (680, 420)
    assert settings["icon_locations"] == {
        "Northstar.app": (180, 260),
        "Applications": (500, 260),
    }


def test_verifier_checks_drag_install_volume_contract() -> None:
    script = (PROJECT_ROOT / "scripts/verify-macos-desktop.sh").read_text()
    assert 'readlink "$verify_mount/Applications"' in script
    assert '"$verify_mount/.background.png"' in script
    assert '"$verify_mount/.DS_Store"' in script


def test_dmg_gates_retry_transient_disk_image_attach_failures() -> None:
    verifier = (PROJECT_ROOT / "scripts/verify-macos-desktop.sh").read_text()
    acceptance = (PROJECT_ROOT / "scripts/desktop-acceptance.sh").read_text()

    assert "for verify_attach_attempt in 1 2 3" in verifier
    assert 'verify_attach_dmg "$verify_dmg" "$verify_mount"' in verifier
    assert "for accept_attach_attempt in 1 2 3" in acceptance
    assert 'accept_attach_dmg "$accept_dmg" "$accept_mount"' in acceptance


def test_macos_ci_builds_real_resources_before_rust_contracts() -> None:
    workflow = (PROJECT_ROOT / ".github/workflows/macos-desktop.yml").read_text()
    build = workflow.index("make desktop-build-ci")
    cargo_test = workflow.index("cargo test --manifest-path frontend/src-tauri/Cargo.toml")

    assert build < cargo_test
    assert workflow.count("make desktop-build-ci") == 1


def test_macos_ci_installs_validation_oracles_for_source_contracts() -> None:
    workflow = (PROJECT_ROOT / ".github/workflows/macos-desktop.yml").read_text()

    assert 'pip install -e "backend[dev,desktop,validation]"' in workflow


def test_release_build_accepts_ci_base_commit_without_local_remote_name() -> None:
    workflow = (PROJECT_ROOT / ".github/workflows/macos-desktop.yml").read_text()
    script = (PROJECT_ROOT / "scripts/build-macos-desktop.sh").read_text()

    assert "NORTHSTAR_BASE_REF: ${{ github.event.pull_request.base.sha || github.sha }}" in workflow
    assert 'desktop_base_ref="${NORTHSTAR_BASE_REF:-us-stock/main}"' in script
    assert 'merge-base --is-ancestor "$desktop_base_ref" HEAD' in script


def test_packaged_acceptance_checks_live_only_factor_evidence_and_no_order_surface() -> None:
    acceptance = (PROJECT_ROOT / "scripts/desktop-acceptance.sh").read_text()

    assert 'accept_stage="packaged API contract"' in acceptance
    assert '"/api/v1/research/factors/{factor_version_id}/evidence"' in acceptance
    assert "mode=%64emo" in acceptance
    assert "desktop_live_only" in acceptance
    assert "accept_demo_body_status" in acceptance
    assert "orders?|brokers?" in acceptance


def test_desktop_specs_exclude_ci_only_numerical_oracles() -> None:
    core_spec = (PROJECT_ROOT / "packaging/northstar-core.spec").read_text()
    agent_spec = (PROJECT_ROOT / "packaging/northstar-agent.spec").read_text()

    for spec in (core_spec, agent_spec):
        assert '"us_stock_quant.infrastructure.analytics_oracle"' in spec
        assert '"quantstats"' in spec
        assert '"skfolio"' in spec


def test_every_provider_link_is_permitted_by_packaged_opener() -> None:
    capability = json.loads(
        (PROJECT_ROOT / "frontend/src-tauri/capabilities/default.json").read_text()
    )
    opener = next(
        item
        for item in capability["permissions"]
        if isinstance(item, dict) and item.get("identifier") == "opener:allow-open-url"
    )
    allowed = {item["url"] for item in opener["allow"]}
    required = {
        url
        for provider in provider_registry().values()
        for url in (provider.registration_url, provider.help_url)
    }

    assert required <= allowed
