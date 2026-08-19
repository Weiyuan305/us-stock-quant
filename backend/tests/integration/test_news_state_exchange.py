from __future__ import annotations

import gzip
import hashlib
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import us_stock_quant.cli as cli_module
import us_stock_quant.infrastructure.news_state_exchange as exchange_module
from us_stock_quant.api.errors import install_error_handlers
from us_stock_quant.api.routes.news import router as news_router
from us_stock_quant.application.container import Container
from us_stock_quant.application.news_universe import NewsUniverseUnavailableError
from us_stock_quant.cli import main
from us_stock_quant.domain.models import DataMode
from us_stock_quant.domain.news import NewsRunStatus
from us_stock_quant.infrastructure.news_repositories import (
    NewsUniverseSnapshotRecord,
    UniverseSymbolRecord,
)


def _seed_news(container: Container) -> None:
    container.data.ensure_demo()
    container.portfolios.import_portfolio(
        "Holding",
        [{"ticker": "AAPL", "shares": 1.0, "cost_basis": 100.0}],
        mode=DataMode.DEMO,
    )
    container.screenings.create(DataMode.DEMO)
    container.news.refresh(mode=DataMode.DEMO, providers=("demo",))


def _read_archive(path: Path) -> list[dict[str, object]]:
    with gzip.open(path, "rt", encoding="utf-8") as stream:
        return [json.loads(line) for line in stream]


def _write_archive(path: Path, lines: list[dict[str, object]]) -> None:
    record_lines = [
        json.dumps(item, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n"
        for item in lines[1:]
    ]
    lines[0]["sha256"] = hashlib.sha256("".join(record_lines).encode()).hexdigest()
    with gzip.open(path, "wt", encoding="utf-8") as stream:
        stream.write(
            json.dumps(lines[0], ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n"
        )
        stream.writelines(record_lines)


def _rehash_record(record: dict[str, object]) -> None:
    canonical_data = json.dumps(
        record["data"], ensure_ascii=False, sort_keys=True, separators=(",", ":")
    )
    record["sha256"] = hashlib.sha256(canonical_data.encode()).hexdigest()


def _canonical_line(value: dict[str, object]) -> bytes:
    return (
        json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n"
    ).encode()


def test_public_state_exchange_is_sanitized_and_idempotent(tmp_path: Path) -> None:
    source = Container.for_demo(tmp_path / "source", inline_runs=True)
    target = Container.for_demo(tmp_path / "target", inline_runs=True)
    archive = tmp_path / "news-state.jsonl.gz"
    try:
        _seed_news(source)
        stored_universe = source.news_repository.latest_universe(DataMode.DEMO)
        assert stored_universe is not None
        assert any(item.ticker == "AAPL" and item.is_holding for item in stored_universe.identities)
        exported = source.news.export_state(archive, public=True)
        assert exported["public"] is True

        with gzip.open(archive, "rt", encoding="utf-8") as stream:
            payload = stream.read()
        assert '"is_holding":false' in payload
        assert '"rule":"holding"' not in payload
        assert not any(key in payload.lower() for key in ('"secret"', '"authorization"'))

        first = target.news.import_state(archive)
        second = target.news.import_state(archive)
        assert first["record_count"] == second["record_count"]
        assert target.news_repository.visible_event_count(mode=DataMode.DEMO) == 6
    finally:
        source.close()
        target.close()


def test_public_state_exchange_excludes_overlay_only_universe_identity(tmp_path: Path) -> None:
    source = Container.for_demo(tmp_path / "source", inline_runs=True)
    archive = tmp_path / "public-overlay.jsonl.gz"
    try:
        _seed_news(source)
        base = source.news_repository.latest_universe(DataMode.DEMO)
        assert base is not None
        source.news_repository.add_universe_snapshot(
            NewsUniverseSnapshotRecord(
                id="news-universe-demo-with-private-overlay",
                screening_id=base.screening_id,
                market_snapshot_id=base.market_snapshot_id,
                mode=DataMode.DEMO,
                source_state="latest_screening",
                identities=(
                    *base.identities,
                    UniverseSymbolRecord(
                        "XOVER",
                        "Private Overlay Corporation",
                        "Technology",
                        "0000009999",
                        None,
                        False,
                        True,
                    ),
                ),
                created_at=datetime.now(UTC) + timedelta(seconds=1),
            )
        )

        source.news.export_state(archive, public=True)
        records = _read_archive(archive)
        universe = next(
            item
            for item in records
            if item["type"] == "universe"
            and item["data"]["id"] == "news-universe-demo-with-private-overlay"  # type: ignore[index]
        )
        tickers = {item["ticker"] for item in universe["data"]["identities"]}  # type: ignore[index]

        assert "AAPL" in tickers
        assert "XOVER" not in tickers
    finally:
        source.close()


def test_import_rejects_manifest_hash_failure_without_mutation(tmp_path: Path) -> None:
    container = Container.for_demo(tmp_path / "runtime", inline_runs=True)
    archive = tmp_path / "invalid.jsonl.gz"
    with gzip.open(archive, "wb") as stream:
        stream.write(
            _canonical_line(
                {
                    "type": "manifest",
                    "schema_version": 1,
                    "exported_at": "2026-08-07T00:00:00Z",
                    "public": True,
                    "sha256": "0" * 64,
                }
            )
        )
    try:
        try:
            container.news.import_state(archive)
        except ValueError as error:
            assert "hash" in str(error).lower()
        else:
            raise AssertionError("invalid manifest must fail")
        assert container.news_repository.visible_event_count() == 0
    finally:
        container.close()


def test_import_rolls_back_every_record_on_late_immutable_conflict(tmp_path: Path) -> None:
    source = Container.for_demo(tmp_path / "source", inline_runs=True)
    target = Container.for_demo(tmp_path / "target", inline_runs=True)
    archive = tmp_path / "conflict.jsonl.gz"
    try:
        _seed_news(source)
        source.news.export_state(archive, public=False)
        lines = _read_archive(archive)
        event_indexes = [index for index, item in enumerate(lines) if item["type"] == "event"]
        duplicate = json.loads(json.dumps(lines[event_indexes[0]]))
        duplicate["data"]["id"] = "zzzz-late-conflicting-event"
        _rehash_record(duplicate)
        lines.insert(event_indexes[-1] + 1, duplicate)
        _write_archive(archive, lines)

        try:
            target.news.import_state(archive)
        except ValueError as error:
            assert "conflict" in str(error).lower()
        else:
            raise AssertionError("immutable conflict must fail")
        assert target.news_repository.visible_event_count() == 0
        assert target.news_repository.latest_universe(DataMode.DEMO) is None
    finally:
        source.close()
        target.close()


def test_import_rejects_type_order_violation_before_mutation(tmp_path: Path) -> None:
    source = Container.for_demo(tmp_path / "source", inline_runs=True)
    target = Container.for_demo(tmp_path / "target", inline_runs=True)
    archive = tmp_path / "out-of-order.jsonl.gz"
    try:
        _seed_news(source)
        source.news.export_state(archive, public=True)
        lines = _read_archive(archive)
        source_index = next(index for index, item in enumerate(lines) if item["type"] == "source")
        event_index = next(index for index, item in enumerate(lines) if item["type"] == "event")
        lines[source_index], lines[event_index] = lines[event_index], lines[source_index]
        _write_archive(archive, lines)

        with pytest.raises(ValueError, match="order"):
            target.news.import_state(archive)
        assert target.news_repository.visible_event_count() == 0
    finally:
        source.close()
        target.close()


def test_import_rejects_nested_credential_key_without_reflecting_value(tmp_path: Path) -> None:
    source = Container.for_demo(tmp_path / "source", inline_runs=True)
    target = Container.for_demo(tmp_path / "target", inline_runs=True)
    archive = tmp_path / "credential.jsonl.gz"
    marker = "credential-marker-must-not-escape"
    try:
        _seed_news(source)
        source.news.export_state(archive, public=False)
        lines = _read_archive(archive)
        source_record = next(item for item in lines if item["type"] == "source")
        source_record["data"]["metadata_json"] = {"authorization": marker}  # type: ignore[index]
        _rehash_record(source_record)
        _write_archive(archive, lines)

        with pytest.raises(ValueError) as captured:
            target.news.import_state(archive)
        assert marker not in str(captured.value)
        assert target.news_repository.visible_event_count() == 0
    finally:
        source.close()
        target.close()


@pytest.mark.parametrize(
    "payload_kind",
    ["source_url", "analysis", "run_error", "provider_error", "provider_null_status"],
)
def test_import_rejects_domain_unsafe_records_even_with_valid_hashes(
    tmp_path: Path,
    payload_kind: str,
) -> None:
    source = Container.for_demo(tmp_path / "source", inline_runs=True)
    target = Container.for_demo(tmp_path / "target", inline_runs=True)
    archive = tmp_path / f"unsafe-{payload_kind}.jsonl.gz"
    try:
        _seed_news(source)
        source.news.export_state(archive, public=False)
        lines = _read_archive(archive)
        if payload_kind == "source_url":
            record = next(item for item in lines if item["type"] == "source")
            record["data"]["canonical_url"] = "javascript:alert(1)"  # type: ignore[index]
            _rehash_record(record)
        elif payload_kind == "analysis":
            event = next(item for item in lines if item["type"] == "event")["data"]
            record = {
                "type": "analysis",
                "data": {
                    "id": "analysis-domain-unsafe",
                    "event_id": event["id"],  # type: ignore[index]
                    "event_version": event["version"],  # type: ignore[index]
                    "prompt_version": "news-v1",
                    "model": "offline-test-model",
                    "state": "succeeded",
                    "analysis_json": {"raw_payload": "private provider response"},
                    "safe_error_json": None,
                    "created_at": event["created_at"],  # type: ignore[index]
                },
                "sha256": "",
            }
            _rehash_record(record)
            run_index = next(index for index, item in enumerate(lines) if item["type"] == "run")
            lines.insert(run_index, record)
        elif payload_kind == "run_error":
            record = next(item for item in lines if item["type"] == "run")
            record["data"]["error_summary_json"] = {"message": "internal stack detail"}  # type: ignore[index]
            _rehash_record(record)
        else:
            record = next(item for item in lines if item["type"] == "provider_run")
            record["data"]["error_json"] = (  # type: ignore[index]
                {"message": "internal provider detail"}
                if payload_kind == "provider_error"
                else {"category": "validation", "retryable": False, "status_code": None}
            )
            _rehash_record(record)
        _write_archive(archive, lines)

        with pytest.raises(ValueError):
            target.news.import_state(archive)
        assert target.news_repository.visible_event_count() == 0
    finally:
        source.close()
        target.close()


def test_import_accepts_fixed_generic_failed_analysis(tmp_path: Path) -> None:
    source = Container.for_demo(tmp_path / "source", inline_runs=True)
    target = Container.for_demo(tmp_path / "target", inline_runs=True)
    archive = tmp_path / "fixed-failed-analysis.jsonl.gz"
    try:
        _seed_news(source)
        source.news.export_state(archive, public=False)
        lines = _read_archive(archive)
        event = next(item for item in lines if item["type"] == "event")["data"]
        record = {
            "type": "analysis",
            "data": {
                "id": "analysis-fixed-failed",
                "event_id": event["id"],  # type: ignore[index]
                "event_version": event["version"],  # type: ignore[index]
                "prompt_version": "news-v1",
                "model": "offline-test-model",
                "state": "failed",
                "analysis_json": {},
                "safe_error_json": {"code": "ai_analysis_failed", "retryable": False},
                "created_at": event["created_at"],  # type: ignore[index]
            },
            "sha256": "",
        }
        _rehash_record(record)
        run_index = next(index for index, item in enumerate(lines) if item["type"] == "run")
        lines.insert(run_index, record)
        _write_archive(archive, lines)

        imported = target.news.import_state(archive)
        assert imported["record_count"] == len(lines) - 1
    finally:
        source.close()
        target.close()


@pytest.mark.parametrize(
    "reasons",
    [
        ["not-an-object"],
        [{"rule": "official", "points": 10}],
        [{"rule": "official", "points": 10, "reason": "Official", "extra": "field"}],
        [{"rule": 1, "points": True, "reason": ""}],
    ],
)
def test_import_rejects_malformed_importance_reasons_before_transaction(
    tmp_path: Path,
    reasons: list[object],
) -> None:
    source = Container.for_demo(tmp_path / "source", inline_runs=True)
    target = Container.for_demo(tmp_path / "target", inline_runs=True)
    archive = tmp_path / "malformed-reasons.jsonl.gz"
    try:
        _seed_news(source)
        source.news.export_state(archive, public=False)
        lines = _read_archive(archive)
        record = next(item for item in lines if item["type"] == "event")
        record["data"]["importance_reasons_json"] = reasons  # type: ignore[index]
        _rehash_record(record)
        _write_archive(archive, lines)

        with pytest.raises(ValueError, match="importance"):
            target.news.import_state(archive)
        assert target.news_repository.visible_event_count() == 0
        assert target.news_repository.latest_universe(DataMode.DEMO) is None
    finally:
        source.close()
        target.close()


@pytest.mark.parametrize(
    "providers",
    [
        ["unknown-provider"],
        ["demo", "demo"],
        [1],
        [],
    ],
)
def test_import_rejects_invalid_requested_providers_before_transaction(
    tmp_path: Path,
    providers: list[object],
) -> None:
    source = Container.for_demo(tmp_path / "source", inline_runs=True)
    target = Container.for_demo(tmp_path / "target", inline_runs=True)
    archive = tmp_path / "invalid-requested-providers.jsonl.gz"
    try:
        _seed_news(source)
        source.news.export_state(archive, public=False)
        lines = _read_archive(archive)
        record = next(item for item in lines if item["type"] == "run")
        record["data"]["requested_providers_json"] = providers  # type: ignore[index]
        _rehash_record(record)
        _write_archive(archive, lines)

        with pytest.raises(ValueError, match="provider"):
            target.news.import_state(archive)
        assert target.news_repository.visible_event_count() == 0
        assert target.news_repository.latest_universe(DataMode.DEMO) is None
    finally:
        source.close()
        target.close()


def test_private_archive_is_readable_through_service_and_api_dtos(tmp_path: Path) -> None:
    source = Container.for_demo(tmp_path / "source", inline_runs=True)
    target = Container.for_demo(tmp_path / "target", inline_runs=True)
    archive = tmp_path / "private-readable.jsonl.gz"
    try:
        _seed_news(source)
        source.news.export_state(archive, public=False)
        target.news.import_state(archive)

        service_events = target.news.list_events(mode=DataMode.DEMO)
        service_runs = target.news.runs(mode=DataMode.DEMO)
        assert service_events["items"]
        assert service_runs["items"]

        app = FastAPI()
        app.state.container = target
        app.include_router(news_router)
        install_error_handlers(app)
        with TestClient(app) as client:
            events = client.get("/api/v1/news/events?mode=demo")
            runs = client.get("/api/v1/news/runs?mode=demo")
        assert events.status_code == 200
        assert runs.status_code == 200
        assert events.json()["items"][0]["id"] == service_events["items"][0]["id"]
        assert runs.json()["items"][0]["id"] == service_runs["items"][0]["id"]
    finally:
        source.close()
        target.close()


@pytest.mark.parametrize("noncanonical", ["manifest", "record"])
def test_import_rejects_noncanonical_raw_json_lines(
    tmp_path: Path,
    noncanonical: str,
) -> None:
    source = Container.for_demo(tmp_path / "source", inline_runs=True)
    target = Container.for_demo(tmp_path / "target", inline_runs=True)
    archive = tmp_path / f"noncanonical-{noncanonical}.jsonl.gz"
    try:
        _seed_news(source)
        source.news.export_state(archive, public=True)
        lines = _read_archive(archive)
        record_lines = [_canonical_line(item) for item in lines[1:]]
        if noncanonical == "record":
            record_lines[0] = (json.dumps(lines[1], ensure_ascii=False) + "\n").encode()
            lines[0]["sha256"] = hashlib.sha256(b"".join(record_lines)).hexdigest()
        manifest_line = _canonical_line(lines[0])
        if noncanonical == "manifest":
            manifest_line = (json.dumps(lines[0], ensure_ascii=False) + "\n").encode()
        with gzip.open(archive, "wb") as stream:
            stream.write(manifest_line)
            stream.writelines(record_lines)

        with pytest.raises(ValueError, match="canonical"):
            target.news.import_state(archive)
        assert target.news_repository.visible_event_count() == 0
    finally:
        source.close()
        target.close()


def test_integer_confidence_is_normalized_for_idempotent_import(tmp_path: Path) -> None:
    source = Container.for_demo(tmp_path / "source", inline_runs=True)
    target = Container.for_demo(tmp_path / "target", inline_runs=True)
    archive = tmp_path / "integer-confidence.jsonl.gz"
    try:
        _seed_news(source)
        source.news.export_state(archive, public=False)
        lines = _read_archive(archive)
        record = next(item for item in lines if item["type"] == "event_symbol")
        record["data"]["confidence"] = 1  # type: ignore[index]
        _rehash_record(record)
        _write_archive(archive, lines)

        first = target.news.import_state(archive)
        second = target.news.import_state(archive)
        assert first["record_count"] == second["record_count"]
    finally:
        source.close()
        target.close()


@pytest.mark.parametrize(
    ("constant", "limit", "message"),
    [
        ("MAX_COMPRESSED_BYTES", 1, "input"),
        ("MAX_UNCOMPRESSED_BYTES", 128, "uncompressed"),
        ("MAX_LINE_BYTES", 128, "line"),
        ("MAX_RECORDS", 1, "record count"),
    ],
)
def test_import_enforces_archive_bounds(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    constant: str,
    limit: int,
    message: str,
) -> None:
    source = Container.for_demo(tmp_path / "source", inline_runs=True)
    target = Container.for_demo(tmp_path / "target", inline_runs=True)
    archive = tmp_path / "bounded.jsonl.gz"
    try:
        _seed_news(source)
        source.news.export_state(archive, public=True)
        monkeypatch.setattr(exchange_module, constant, limit)

        with pytest.raises(ValueError, match=message):
            target.news.import_state(archive)
        assert target.news_repository.visible_event_count() == 0
    finally:
        source.close()
        target.close()


def test_news_state_exchange_cli_round_trip(tmp_path: Path, capsys) -> None:  # type: ignore[no-untyped-def]
    runtime = tmp_path / "runtime"
    archive = tmp_path / "state.jsonl.gz"
    assert main(["--runtime", str(runtime), "seed-demo"]) == 0
    capsys.readouterr()
    assert main(["--runtime", str(runtime), "screen", "--mode", "demo"]) == 0
    capsys.readouterr()
    assert (
        main(
            [
                "--runtime",
                str(runtime),
                "refresh-news",
                "--mode",
                "demo",
                "--phase",
                "incremental",
            ]
        )
        == 0
    )
    refreshed = json.loads(capsys.readouterr().out)
    assert refreshed["status"] in {"succeeded", "skipped"}
    assert (
        main(
            [
                "--runtime",
                str(runtime),
                "export-news-state",
                "--output",
                str(archive),
                "--public",
            ]
        )
        == 0
    )
    exported = json.loads(capsys.readouterr().out)
    assert exported["schema_version"] == 1


def test_news_cli_validation_is_fixed_and_does_not_echo_input(tmp_path: Path, capsys) -> None:  # type: ignore[no-untyped-def]
    result = main(
        [
            "--runtime",
            str(tmp_path / "runtime"),
            "refresh-news",
            "--mode",
            "live",
            "--phase",
            "fixed",
            "--providers",
            "credential-bearing-invalid-provider",
        ]
    )

    assert result == 2
    body = capsys.readouterr().out
    assert "credential-bearing-invalid-provider" not in body
    assert json.loads(body)["error"]["retryable"] is False


@pytest.mark.parametrize("bootstrap", [False, True])
def test_live_universe_bootstrap_is_explicit_and_runs_once(
    tmp_path: Path,
    capsys,
    monkeypatch: pytest.MonkeyPatch,
    bootstrap: bool,
) -> None:  # type: ignore[no-untyped-def]
    calls: list[str] = []
    attempts = 0

    def refresh_news(**_kwargs):  # type: ignore[no-untyped-def]
        nonlocal attempts
        attempts += 1
        calls.append("news.refresh")
        if attempts == 1:
            raise NewsUniverseUnavailableError()
        return type("Result", (), {"run_id": "live-news-run", "status": NewsRunStatus.SUCCEEDED})()

    fake = type(
        "FakeContainer",
        (),
        {
            "news": type("News", (), {"refresh": staticmethod(refresh_news)})(),
            "live_publication": type(
                "LivePublication",
                (),
                {
                    "run": staticmethod(
                        lambda *, years: calls.append(f"live_publication.run:{years}")
                    )
                },
            )(),
            "close": staticmethod(lambda: calls.append("container.close")),
        },
    )()
    monkeypatch.setattr(
        cli_module,
        "Container",
        type("Factory", (), {"for_demo": staticmethod(lambda _runtime: fake)}),
    )
    arguments = [
        "--runtime",
        str(tmp_path / "runtime"),
        "refresh-news",
        "--mode",
        "live",
        "--phase",
        "incremental",
        "--providers",
        "sec",
    ]
    if bootstrap:
        arguments.append("--bootstrap-live-universe")

    exit_code = main(arguments)
    output = json.loads(capsys.readouterr().out)

    if bootstrap:
        assert exit_code == 0
        assert calls == [
            "news.refresh",
            "live_publication.run:2",
            "news.refresh",
            "container.close",
        ]
        assert output == {"run_id": "live-news-run", "status": "succeeded"}
    else:
        assert exit_code == 2
        assert calls == ["news.refresh", "container.close"]
        assert output["error"]["code"] == "news_universe_unavailable"


def test_cli_close_failure_uses_fixed_envelope_without_overriding_command_error(
    tmp_path: Path,
    capsys,
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # type: ignore[no-untyped-def]
    marker = "authorization=close-secret-value"

    def unavailable(**_kwargs):  # type: ignore[no-untyped-def]
        raise NewsUniverseUnavailableError()

    def fail_close() -> None:
        raise RuntimeError(marker)

    fake = type(
        "FakeContainer",
        (),
        {
            "news": type("News", (), {"refresh": staticmethod(unavailable)})(),
            "close": staticmethod(fail_close),
        },
    )()
    monkeypatch.setattr(
        cli_module,
        "Container",
        type("Factory", (), {"for_demo": staticmethod(lambda _runtime: fake)}),
    )

    result = main(
        [
            "--runtime",
            str(tmp_path / "runtime"),
            "refresh-news",
            "--mode",
            "live",
            "--phase",
            "incremental",
            "--providers",
            "sec",
        ]
    )
    output = capsys.readouterr().out

    assert result == 2
    assert marker not in output
    assert json.loads(output)["error"] == {
        "code": "news_universe_unavailable",
        "message": "The command could not be completed.",
        "details": {},
        "retryable": False,
    }


def test_cli_close_failure_replaces_success_with_one_fixed_error_envelope(
    tmp_path: Path,
    capsys,
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # type: ignore[no-untyped-def]
    marker = "secret=close-success-marker"
    snapshot = type(
        "Snapshot",
        (),
        {"id": "snapshot-private", "mode": DataMode.DEMO, "latest_session": "2026-08-10"},
    )()
    fake = type(
        "FakeContainer",
        (),
        {
            "data": type("Data", (), {"ensure_demo": staticmethod(lambda: snapshot)})(),
            "close": staticmethod(lambda: (_ for _ in ()).throw(RuntimeError(marker))),
        },
    )()
    monkeypatch.setattr(
        cli_module,
        "Container",
        type("Factory", (), {"for_demo": staticmethod(lambda _runtime: fake)}),
    )

    result = main(["--runtime", str(tmp_path / "runtime"), "seed-demo"])
    output = capsys.readouterr().out

    assert result == 2
    assert marker not in output
    assert "snapshot-private" not in output
    assert json.loads(output)["error"]["code"] == "cli_shutdown_failed"
