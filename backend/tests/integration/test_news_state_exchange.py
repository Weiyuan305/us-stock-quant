from __future__ import annotations

import gzip
import hashlib
import json
from pathlib import Path

import pytest

import us_stock_quant.cli as cli_module
import us_stock_quant.infrastructure.news_state_exchange as exchange_module
from us_stock_quant.application.container import Container
from us_stock_quant.application.news_universe import NewsUniverseUnavailableError
from us_stock_quant.cli import main
from us_stock_quant.domain.models import DataMode
from us_stock_quant.domain.news import NewsRunStatus


def _seed_news(container: Container) -> None:
    container.data.ensure_demo()
    container.portfolios.import_portfolio(
        "Holding",
        [{"ticker": "AAPL", "shares": 1.0, "cost_basis": 100.0}],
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


def test_import_rejects_manifest_hash_failure_without_mutation(tmp_path: Path) -> None:
    container = Container.for_demo(tmp_path / "runtime", inline_runs=True)
    archive = tmp_path / "invalid.jsonl.gz"
    with gzip.open(archive, "wt", encoding="utf-8") as stream:
        stream.write(
            json.dumps(
                {
                    "type": "manifest",
                    "schema_version": 1,
                    "exported_at": "2026-08-07T00:00:00Z",
                    "public": True,
                    "sha256": "0" * 64,
                }
            )
            + "\n"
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
            "data": type(
                "Data",
                (),
                {
                    "refresh_live": staticmethod(
                        lambda *, years: calls.append(f"data.refresh_live:{years}")
                    )
                },
            )(),
            "screenings": type(
                "Screenings",
                (),
                {
                    "create": staticmethod(
                        lambda mode: calls.append(f"screenings.create:{mode.value}")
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
            "data.refresh_live:2",
            "screenings.create:live",
            "news.refresh",
            "container.close",
        ]
        assert output == {"run_id": "live-news-run", "status": "succeeded"}
    else:
        assert exit_code == 2
        assert calls == ["news.refresh", "container.close"]
        assert output["error"]["code"] == "news_universe_unavailable"
