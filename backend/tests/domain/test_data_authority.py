from datetime import UTC, datetime

import pytest

from us_stock_quant.domain.data_authority import (
    DataAuthorityManifest,
    DataUsageGrant,
    SourceEvidence,
)
from us_stock_quant.domain.data_bootstrap import (
    AuthorityReadiness,
    BootstrapTask,
    SourceReceipt,
    UniverseSnapshotEvidence,
)

NOW = datetime(2026, 8, 27, 12, tzinfo=UTC)


def _grant(provider: str, dataset: str) -> DataUsageGrant:
    return DataUsageGrant.create(
        provider=provider,
        dataset=dataset,
        license_attestation_id="a" * 64,
        permissions=(
            "derived_storage",
            "historical_backtest",
            "live_decision",
            "raw_storage",
        ),
        expires_at=datetime(2027, 8, 27, 12, tzinfo=UTC),
    )


def test_manifest_is_canonical_and_binds_every_source() -> None:
    source = SourceEvidence.create(
        grant=_grant("alpaca_sip", "us_equity_daily_bars"),
        purpose="live_decision",
        evidence_ids=("b" * 64,),
        row_count=2,
        latest_available_at=NOW,
        content_checksum="c" * 64,
    )
    manifest = DataAuthorityManifest.create(
        purpose="live_decision",
        as_of=NOW,
        universe_checksum="d" * 64,
        sources=(source,),
        exclusions=(),
    )

    assert manifest.schema_version == 1
    assert manifest.sources == (source,)
    assert len(manifest.checksum) == 64
    assert manifest == DataAuthorityManifest.create(
        purpose="live_decision",
        as_of=NOW,
        universe_checksum="d" * 64,
        sources=(source,),
        exclusions=(),
    )


def test_source_rejects_a_purpose_not_present_in_the_grant() -> None:
    grant = DataUsageGrant.create(
        provider="sec_edgar",
        dataset="company_facts",
        license_attestation_id="a" * 64,
        permissions=("derived_storage", "live_decision"),
        expires_at=datetime(2027, 8, 27, 12, tzinfo=UTC),
    )

    with pytest.raises(ValueError, match="purpose is not permitted"):
        SourceEvidence.create(
            grant=grant,
            purpose="historical_backtest",
            evidence_ids=("b" * 64,),
            row_count=1,
            latest_available_at=NOW,
            content_checksum="c" * 64,
        )


def test_source_preserves_a_verified_empty_event_result() -> None:
    source = SourceEvidence.create(
        grant=_grant("alpaca_corporate_actions", "us_equity_corporate_actions"),
        purpose="live_decision",
        evidence_ids=("b" * 64,),
        row_count=0,
        latest_available_at=NOW,
        content_checksum="c" * 64,
    )

    assert source.row_count == 0

    with pytest.raises(ValueError, match="source evidence is invalid"):
        SourceEvidence.create(
            grant=_grant("alpaca_corporate_actions", "us_equity_corporate_actions"),
            purpose="live_decision",
            evidence_ids=("b" * 64,),
            row_count=-1,
            latest_available_at=NOW,
            content_checksum="c" * 64,
        )


def test_source_rejects_an_empty_non_event_dataset() -> None:
    with pytest.raises(ValueError, match="source evidence is invalid"):
        SourceEvidence.create(
            grant=_grant("alpaca_sip", "us_equity_daily_bars"),
            purpose="live_decision",
            evidence_ids=("b" * 64,),
            row_count=0,
            latest_available_at=NOW,
            content_checksum="c" * 64,
        )


def test_manifest_rejects_a_grant_expired_at_its_as_of_time() -> None:
    source = SourceEvidence.create(
        grant=DataUsageGrant.create(
            provider="alpaca_sip",
            dataset="us_equity_daily_bars",
            license_attestation_id="a" * 64,
            permissions=("live_decision",),
            expires_at=NOW,
        ),
        purpose="live_decision",
        evidence_ids=("b" * 64,),
        row_count=1,
        latest_available_at=NOW,
        content_checksum="c" * 64,
    )

    with pytest.raises(ValueError, match="grant is expired"):
        DataAuthorityManifest.create(
            purpose="live_decision",
            as_of=NOW,
            universe_checksum="d" * 64,
            sources=(source,),
            exclusions=(),
        )


def test_manifest_rejects_source_for_a_different_purpose() -> None:
    source = SourceEvidence.create(
        grant=_grant("sec_edgar", "company_facts"),
        purpose="historical_backtest",
        evidence_ids=("b" * 64,),
        row_count=1,
        latest_available_at=NOW,
        content_checksum="c" * 64,
    )

    with pytest.raises(ValueError, match="source purpose does not match"):
        DataAuthorityManifest.create(
            purpose="live_decision",
            as_of=NOW,
            universe_checksum="d" * 64,
            sources=(source,),
            exclusions=(),
        )


def test_manifest_rejects_evidence_unavailable_at_its_as_of_time() -> None:
    source = SourceEvidence.create(
        grant=_grant("sec_edgar", "company_facts"),
        purpose="historical_backtest",
        evidence_ids=("b" * 64,),
        row_count=1,
        latest_available_at=datetime(2026, 8, 27, 12, 0, 1, tzinfo=UTC),
        content_checksum="c" * 64,
    )

    with pytest.raises(ValueError, match="evidence is unavailable"):
        DataAuthorityManifest.create(
            purpose="historical_backtest",
            as_of=NOW,
            universe_checksum="d" * 64,
            sources=(source,),
            exclusions=(),
        )


def test_manifest_v2_binds_receipts_universe_readiness_and_parent() -> None:
    grant = _grant("twelve_data_bars", "us_equity_daily_bars")
    source = SourceEvidence.create(
        grant=grant,
        purpose="historical_backtest",
        evidence_ids=("b" * 64,),
        row_count=2518,
        latest_available_at=NOW,
        content_checksum="c" * 64,
    )
    task = BootstrapTask.create(
        provider=grant.provider,
        dataset=grant.dataset,
        symbol="INTC",
        start=datetime(2016, 8, 28, tzinfo=UTC).date(),
        end=NOW.date(),
        parameters={"adjust": "none", "interval": "1day"},
        priority=0,
        credit_cost=1,
        created_at=NOW,
    )
    receipt = SourceReceipt.create(
        task=task,
        received_at=NOW,
        available_at=NOW,
        raw_sha256="d" * 64,
        normalized_sha256="e" * 64,
        parser_version="twelve-daily-v1",
        license_ref=grant.license_attestation_id,
        row_count=2518,
    )
    universe = UniverseSnapshotEvidence.create(
        as_of=NOW.date(),
        source_revision="123456789",
        revision_timestamp=NOW,
        members_sha256="f" * 64,
        attribution="Wikipedia contributors",
        license_url="https://creativecommons.org/licenses/by-sa/4.0/",
        reconstruction_version="wikimedia-sp500-v1",
    )
    readiness = AuthorityReadiness.create(
        state="ready",
        eligible_symbols=("INTC",),
        blocked_symbols=(),
        completed=1,
        total=1,
        next_retry_at=None,
    )

    manifest = DataAuthorityManifest.create_v2(
        purpose="historical_backtest",
        as_of=NOW,
        universe_checksum=universe.members_sha256,
        sources=(source,),
        exclusions=(),
        receipts=(receipt,),
        reconciliations=(),
        universe=universe,
        readiness=readiness,
        parent_manifest_id="1" * 64,
    )

    assert manifest.schema_version == 2
    assert manifest.receipts == (receipt,)
    assert manifest.universe == universe
    assert manifest.readiness == readiness
    assert manifest.parent_manifest_id == "1" * 64
    assert len(manifest.checksum) == 64


def test_manifest_v2_rejects_receipt_without_matching_grant_attestation() -> None:
    grant = _grant("twelve_data_bars", "us_equity_daily_bars")
    source = SourceEvidence.create(
        grant=grant,
        purpose="historical_backtest",
        evidence_ids=("b" * 64,),
        row_count=1,
        latest_available_at=NOW,
        content_checksum="c" * 64,
    )
    task = BootstrapTask.create(
        provider=grant.provider,
        dataset=grant.dataset,
        symbol="INTC",
        start=NOW.date(),
        end=NOW.date(),
        parameters={"adjust": "none"},
        priority=0,
        credit_cost=1,
        created_at=NOW,
    )
    receipt = SourceReceipt.create(
        task=task,
        received_at=NOW,
        available_at=NOW,
        raw_sha256="d" * 64,
        normalized_sha256="e" * 64,
        parser_version="twelve-daily-v1",
        license_ref="9" * 64,
        row_count=1,
    )
    universe = UniverseSnapshotEvidence.create(
        as_of=NOW.date(),
        source_revision="123456789",
        revision_timestamp=NOW,
        members_sha256="f" * 64,
        attribution="Wikipedia contributors",
        license_url="https://creativecommons.org/licenses/by-sa/4.0/",
        reconstruction_version="wikimedia-sp500-v1",
    )
    readiness = AuthorityReadiness.create(
        state="ready",
        eligible_symbols=("INTC",),
        blocked_symbols=(),
        completed=1,
        total=1,
        next_retry_at=None,
    )

    with pytest.raises(ValueError, match="receipt license"):
        DataAuthorityManifest.create_v2(
            purpose="historical_backtest",
            as_of=NOW,
            universe_checksum=universe.members_sha256,
            sources=(source,),
            exclusions=(),
            receipts=(receipt,),
            reconciliations=(),
            universe=universe,
            readiness=readiness,
            parent_manifest_id=None,
        )
