from __future__ import annotations

import importlib.util
import io
import struct
import sys
import zipfile
from datetime import UTC, datetime
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

PROJECT_ROOT = Path(__file__).resolve().parents[3]
RESTORE_SCRIPT = PROJECT_ROOT / "scripts" / "restore_news_state.py"
WORKFLOW = PROJECT_ROOT / ".github" / "workflows" / "news-refresh.yml"


def _load_restore_module() -> ModuleType:
    spec = importlib.util.spec_from_file_location("restore_news_state", RESTORE_SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


restore = _load_restore_module()


def artifact(
    artifact_id: int,
    name: str,
    *,
    run_id: int,
    created: str,
    expired: bool = False,
    expires_at: str = "2026-09-01T00:00:00Z",
    conclusion: str | None = None,
    archive_url: str | None = None,
) -> dict[str, Any]:
    workflow_run: dict[str, Any] = {"id": run_id}
    if conclusion is not None:
        workflow_run["conclusion"] = conclusion
    return {
        "id": artifact_id,
        "name": name,
        "created_at": created,
        "expires_at": expires_at,
        "expired": expired,
        "archive_download_url": archive_url
        or f"https://api.github.com/repos/owner/repo/actions/artifacts/{artifact_id}/zip",
        "workflow_run": workflow_run,
    }


def zip_bytes(files: dict[str, bytes], *, compression: int = zipfile.ZIP_DEFLATED) -> bytes:
    payload = io.BytesIO()
    with zipfile.ZipFile(payload, "w", compression=compression) as archive:
        for name, content in files.items():
            archive.writestr(name, content)
    return payload.getvalue()


def zip_with_claimed_size(name: str, content: bytes, claimed_size: int) -> bytes:
    payload = bytearray(zip_bytes({name: content}, compression=zipfile.ZIP_STORED))
    central = payload.index(b"PK\x01\x02")
    struct.pack_into("<I", payload, central + 24, claimed_size)
    return bytes(payload)


class FakeApi:
    def __init__(
        self,
        *,
        pages: dict[int, dict[str, Any]] | None = None,
        downloads: dict[str, bytes] | None = None,
        runs: dict[int, dict[str, Any]] | None = None,
        run_errors: dict[int, Exception] | None = None,
        error: Exception | None = None,
    ) -> None:
        self.pages = pages or {1: {"total_count": 0, "artifacts": []}}
        self.downloads = downloads or {}
        self.runs = runs or {}
        self.run_errors = run_errors or {}
        self.error = error
        self.list_calls: list[tuple[str, int, int]] = []
        self.run_calls: list[tuple[str, int]] = []
        self.download_calls: list[str] = []

    def list_artifacts(self, *, repository: str, page: int, per_page: int) -> dict[str, Any]:
        self.list_calls.append((repository, page, per_page))
        if self.error is not None:
            raise self.error
        return self.pages.get(page, {"total_count": 0, "artifacts": []})

    def get_workflow_run(self, *, repository: str, run_id: int) -> dict[str, Any]:
        self.run_calls.append((repository, run_id))
        if run_id in self.run_errors:
            raise self.run_errors[run_id]
        return self.runs.get(run_id, {})

    def download_artifact(self, archive_url: str) -> bytes:
        self.download_calls.append(archive_url)
        if self.error is not None:
            raise self.error
        return self.downloads[archive_url]


def test_selects_newest_successful_prior_artifact_and_breaks_ties_by_id() -> None:
    selected = restore.select_artifact(
        artifacts=[
            artifact(9, "northstar-news-state-103", run_id=103, created="2026-08-07T12:00:00Z"),
            artifact(
                8,
                "northstar-news-state-102-failed",
                run_id=102,
                created="2026-08-07T11:59:00Z",
                conclusion="failure",
            ),
            artifact(6, "northstar-news-state-102", run_id=102, created="2026-08-07T11:00:00Z"),
            artifact(7, "northstar-news-state-101", run_id=101, created="2026-08-07T11:00:00Z"),
            artifact(10, "northstar-news-report-101", run_id=101, created="2026-08-07T12:30:00Z"),
        ],
        current_run_id=103,
        now=datetime(2026, 8, 7, 12, 5, tzinfo=UTC),
    )

    assert selected is not None
    assert selected.id == 7


def test_select_rejects_expired_future_and_malformed_artifacts() -> None:
    selected = restore.select_artifact(
        artifacts=[
            artifact(
                1,
                "northstar-news-state-expired-flag",
                run_id=1,
                created="2026-08-07T10:00:00Z",
                expired=True,
            ),
            artifact(
                2,
                "northstar-news-state-expired-clock",
                run_id=2,
                created="2026-08-07T10:30:00Z",
                expires_at="2026-08-07T11:00:00Z",
            ),
            artifact(3, "northstar-news-state-future", run_id=104, created="2026-08-07T11:00:00Z"),
            {"id": "not-an-int", "name": "northstar-news-state-malformed"},
        ],
        current_run_id=103,
        now=datetime(2026, 8, 7, 12, 0, tzinfo=UTC),
    )

    assert selected is None


def test_restore_paginates_by_100_and_downloads_the_advertised_archive(tmp_path: Path) -> None:
    decoys = [
        artifact(
            index,
            f"northstar-news-state-expired-{index}",
            run_id=index,
            created="2026-08-01T00:00:00Z",
            expired=True,
        )
        for index in range(1, 101)
    ]
    chosen = artifact(101, "northstar-news-state-101", run_id=101, created="2026-08-07T11:00:00Z")
    archive_url = chosen["archive_download_url"]
    api = FakeApi(
        pages={
            1: {"total_count": 101, "artifacts": decoys},
            2: {"total_count": 101, "artifacts": [chosen]},
        },
        downloads={archive_url: zip_bytes({"news-state.jsonl.gz": b"portable-state"})},
        runs={101: {"status": "completed", "conclusion": "success"}},
    )

    restored = restore.restore_latest_news_state(
        api=api,
        repository="owner/repo",
        output_dir=tmp_path,
        current_run_id=102,
        now=datetime(2026, 8, 7, 12, 0, tzinfo=UTC),
    )

    assert restored == tmp_path / "news-state.jsonl.gz"
    assert restored.read_bytes() == b"portable-state"
    assert api.list_calls == [("owner/repo", 1, 100), ("owner/repo", 2, 100)]
    assert api.run_calls == [("owner/repo", 101)]
    assert api.download_calls == [archive_url]


@pytest.mark.parametrize(
    "run_payload",
    [
        {},
        {"status": None, "conclusion": None},
        {"status": "in_progress", "conclusion": None},
        {"status": "completed", "conclusion": "failure"},
    ],
)
def test_restore_rejects_missing_null_incomplete_or_failed_run_status(
    tmp_path: Path, run_payload: dict[str, Any]
) -> None:
    item = artifact(11, "northstar-news-state-11", run_id=11, created="2026-08-07T11:00:00Z")
    url = item["archive_download_url"]
    api = FakeApi(
        pages={1: {"total_count": 1, "artifacts": [item]}},
        downloads={url: zip_bytes({"news-state.jsonl.gz": b"unsafe-to-restore"})},
        runs={11: run_payload},
    )

    restored = restore.restore_latest_news_state(
        api=api,
        repository="owner/repo",
        output_dir=tmp_path,
        current_run_id=12,
        now=datetime(2026, 8, 7, 12, 0, tzinfo=UTC),
    )

    assert restored is None
    assert api.run_calls == [("owner/repo", 11)]
    assert api.download_calls == []


def test_restore_skips_run_lookup_failure_without_leaking_and_falls_back(
    tmp_path: Path,
) -> None:
    newer = artifact(12, "northstar-news-state-12", run_id=12, created="2026-08-07T11:30:00Z")
    older = artifact(11, "northstar-news-state-11", run_id=11, created="2026-08-07T11:00:00Z")
    newer_url = newer["archive_download_url"]
    older_url = older["archive_download_url"]
    marker = "https://api.github.com/private?" + "token=credential-bearing-query"
    api = FakeApi(
        pages={1: {"total_count": 2, "artifacts": [newer, older]}},
        downloads={
            newer_url: zip_bytes({"news-state.jsonl.gz": b"newer"}),
            older_url: zip_bytes({"news-state.jsonl.gz": b"older"}),
        },
        runs={11: {"status": "completed", "conclusion": "success"}},
        run_errors={12: RuntimeError(marker)},
    )

    restored = restore.restore_latest_news_state(
        api=api,
        repository="owner/repo",
        output_dir=tmp_path,
        current_run_id=13,
        now=datetime(2026, 8, 7, 12, 0, tzinfo=UTC),
    )

    assert restored is not None
    assert restored.read_bytes() == b"older"
    assert api.run_calls == [("owner/repo", 12), ("owner/repo", 11)]
    assert api.download_calls == [older_url]
    assert marker not in restored.read_text(encoding="utf-8")


def test_restore_checks_each_candidate_run_once_and_uses_newest_success(tmp_path: Path) -> None:
    same_run_old = artifact(
        20,
        "northstar-news-state-20-old",
        run_id=20,
        created="2026-08-07T10:00:00Z",
    )
    same_run_new = artifact(
        21,
        "northstar-news-state-20-new",
        run_id=20,
        created="2026-08-07T11:00:00Z",
    )
    url = same_run_new["archive_download_url"]
    api = FakeApi(
        pages={1: {"total_count": 2, "artifacts": [same_run_old, same_run_new]}},
        downloads={url: zip_bytes({"news-state.jsonl.gz": b"newest"})},
        runs={20: {"status": "completed", "conclusion": "success"}},
    )

    restored = restore.restore_latest_news_state(
        api=api,
        repository="owner/repo",
        output_dir=tmp_path,
        current_run_id=21,
        now=datetime(2026, 8, 7, 12, 0, tzinfo=UTC),
    )

    assert restored is not None
    assert restored.read_bytes() == b"newest"
    assert api.run_calls == [("owner/repo", 20)]
    assert api.download_calls == [url]


def test_no_previous_artifact_is_a_clean_bootstrap(tmp_path: Path) -> None:
    api = FakeApi()

    restored = restore.restore_latest_news_state(
        api=api,
        repository="owner/repo",
        output_dir=tmp_path,
        current_run_id=10,
        now=datetime(2026, 8, 7, 12, 0, tzinfo=UTC),
    )

    assert restored is None
    assert not (tmp_path / "news-state.jsonl.gz").exists()
    assert api.download_calls == []


@pytest.mark.parametrize("total_count", [-1, True, "one"])
def test_restore_rejects_malformed_pagination_metadata(tmp_path: Path, total_count: object) -> None:
    api = FakeApi(pages={1: {"total_count": total_count, "artifacts": []}})

    with pytest.raises((TypeError, ValueError), match="invalid artifact response"):
        restore.restore_latest_news_state(
            api=api,
            repository="owner/repo",
            output_dir=tmp_path,
            current_run_id=10,
            now=datetime(2026, 8, 7, 12, 0, tzinfo=UTC),
        )


@pytest.mark.parametrize(
    "members",
    [
        {"../news-state.jsonl.gz": b"private"},
        {"folder/news-state.jsonl.gz": b"private"},
        {"folder\\news-state.jsonl.gz": b"private"},
        {"quant.sqlite3": b"private"},
        {"news-state.jsonl.gz": b"state", "news-report.json": b"report"},
    ],
)
def test_extract_rejects_zip_slip_and_unexpected_members(
    tmp_path: Path, members: dict[str, bytes]
) -> None:
    with pytest.raises(ValueError, match="unsafe artifact"):
        restore.extract_news_state(zip_bytes(members), tmp_path)


def test_extract_rejects_member_over_100_mib_before_reading(tmp_path: Path) -> None:
    oversized = zip_with_claimed_size(
        "news-state.jsonl.gz",
        b"small",
        restore.MAX_UNCOMPRESSED_BYTES + 1,
    )

    with pytest.raises(ValueError, match="unsafe artifact"):
        restore.extract_news_state(oversized, tmp_path)


def test_extract_verifies_crc_and_preserves_existing_state_on_failure(tmp_path: Path) -> None:
    destination = tmp_path / "news-state.jsonl.gz"
    destination.write_bytes(b"known-good")
    corrupt = bytearray(
        zip_bytes({"news-state.jsonl.gz": b"portable-state"}, compression=zipfile.ZIP_STORED)
    )
    local_header = corrupt.index(b"PK\x03\x04")
    name_length = struct.unpack_from("<H", corrupt, local_header + 26)[0]
    extra_length = struct.unpack_from("<H", corrupt, local_header + 28)[0]
    content_offset = local_header + 30 + name_length + extra_length
    corrupt[content_offset] ^= 0xFF

    with pytest.raises(ValueError, match="unsafe artifact"):
        restore.extract_news_state(bytes(corrupt), tmp_path)

    assert destination.read_bytes() == b"known-good"


def test_cli_prints_only_fixed_status_for_bootstrap_and_restore(tmp_path: Path, capsys) -> None:  # type: ignore[no-untyped-def]
    empty = FakeApi()
    result = restore.main(
        [
            "--repository",
            "owner/repo",
            "--token-env",
            "TEST_GITHUB_TOKEN",
            "--current-run-id",
            "12",
            "--output",
            str(tmp_path),
        ],
        environ={"TEST_GITHUB_TOKEN": "fixture-token"},
        api_factory=lambda _token: empty,
    )
    assert result == 0
    assert capsys.readouterr().out == "bootstrap\n"

    item = artifact(11, "northstar-news-state-11", run_id=11, created="2026-08-07T11:00:00Z")
    url = item["archive_download_url"]
    available = FakeApi(
        pages={1: {"total_count": 1, "artifacts": [item]}},
        downloads={url: zip_bytes({"news-state.jsonl.gz": b"state"})},
        runs={11: {"status": "completed", "conclusion": "success"}},
    )
    result = restore.main(
        [
            "--repository",
            "owner/repo",
            "--token-env",
            "TEST_GITHUB_TOKEN",
            "--current-run-id",
            "12",
            "--output",
            str(tmp_path),
        ],
        environ={"TEST_GITHUB_TOKEN": "fixture-token"},
        api_factory=lambda _token: available,
    )
    assert result == 0
    assert capsys.readouterr().out == "restored\n"


def test_cli_failure_never_prints_token_url_or_exception(tmp_path: Path, capsys) -> None:  # type: ignore[no-untyped-def]
    token = "credential-bearing-token-value"
    marker = "https://api.github.com/private?" + "token=credential-bearing-query"
    api = FakeApi(error=RuntimeError(f"authorization={token} {marker}"))

    result = restore.main(
        [
            "--repository",
            "owner/repo",
            "--token-env",
            "TEST_GITHUB_TOKEN",
            "--current-run-id",
            "12",
            "--output",
            str(tmp_path),
        ],
        environ={"TEST_GITHUB_TOKEN": token},
        api_factory=lambda _token: api,
    )

    output = capsys.readouterr()
    assert result == 2
    assert output.out == "restore_failed\n"
    assert output.err == ""
    assert token not in output.out
    assert marker not in output.out


def test_workflow_has_exact_timezone_aware_slots_and_mapping() -> None:
    text = WORKFLOW.read_text(encoding="utf-8")
    mappings = {
        "0 6 * * 1-5": "06:00",
        "30 7 * * 1-5": "07:30",
        "45 8 * * 1-5": "08:45",
        "45 9 * * 1-5": "09:45",
        "30 11 * * 1-5": "11:30",
        "0 14 * * 1-5": "14:00",
        "15 16 * * 1-5": "16:15",
        "0 20 * * 1-5": "20:00",
        "0 12 * * *": "non-trading-12:00",
    }

    assert text.count("timezone: America/New_York") == 9
    for cron, slot in mappings.items():
        assert f'cron: "{cron}"' in text
        assert f'"{cron}") slot="{slot}" ;;' in text
    assert "workflow_dispatch:" in text
    assert "- incremental" in text
    assert 'phase="incremental"' in text


def test_workflow_uses_only_safe_artifacts_and_named_secret_environment() -> None:
    text = WORKFLOW.read_text(encoding="utf-8")
    expected_names = {
        "ALPACA_API_KEY",
        "ALPACA_SECRET_KEY",
        "SEC_USER_AGENT",
        "FINNHUB_API_KEY",
        "MARKETAUX_API_TOKEN",
        "ALPHA_VANTAGE_API_KEY",
        "NEWS_AI_BASE_URL",
        "NEWS_AI_API_KEY",
        "NEWS_AI_MODEL",
    }

    for name in expected_names:
        assert f"{name}: ${{{{ secrets.{name} }}}}" in text
    assert "GITHUB_TOKEN: ${{ github.token }}" in text
    assert text.count("retention-days: 30") == 2
    assert text.count("path: runtime/news-state.jsonl.gz") == 1
    assert text.count("path: runtime/news-report.json") == 1
    assert "path: runtime/quant.sqlite3" not in text
    assert "--public" in text
    assert text.index("node scripts/verify-no-secret.mjs") < text.index("Upload sanitized state")
    assert text.index("Export sanitized state") < text.index("Upload sanitized state")
    assert "- name: Verify no secrets\n        if: always()\n        id: secret_scan" in text
    assert (
        "- name: Upload safe run report\n"
        "        if: always() && steps.secret_scan.outcome == 'success'"
    ) in text
    assert "set -x" not in text
    assert "printenv" not in text
    assert "refresh-news --mode live --phase incremental --bootstrap-live-universe" in text
    assert (
        'refresh-news --mode live --phase fixed --slot "${{ steps.slot.outputs.slot }}" '
        "--bootstrap-live-universe"
    ) in text
