from __future__ import annotations

from datetime import UTC, datetime

from fastapi import APIRouter, Depends
from sqlalchemy import select

from us_stock_quant.api.routes.dependencies import get_container
from us_stock_quant.api.schemas import OperationsStatusRead
from us_stock_quant.application.container import Container
from us_stock_quant.domain.calendar import TradingCalendar
from us_stock_quant.domain.models import DataMode
from us_stock_quant.infrastructure.orm import (
    ActiveStrategyORM,
    CorporateActionMatchORM,
    MarketEvidenceReceiptORM,
    SignalBatchORM,
    SignalORM,
    SignalOutcomeORM,
)

router = APIRouter(prefix="/api/v1/operations", tags=["operations"])


def _utc(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    if value.tzinfo is None or value.utcoffset() is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def _sip_state(
    container: Container,
    latest_receipt: MarketEvidenceReceiptORM | None,
) -> str:
    if latest_receipt is None or container.market_evidence is None:
        return "unavailable"
    try:
        receipt_id = str(latest_receipt.id)
        snapshot = container.data.active_snapshot(DataMode.LIVE)
        universe = container.data.read_frame("universe", DataMode.LIVE)
        required = set(universe["ticker"].astype(str).str.upper())
        portfolio = container.portfolios.default(DataMode.LIVE)
        if portfolio is not None:
            required.update(str(item["ticker"]).upper() for item in portfolio.get("positions", ()))
        required.update({"SPY", "QQQ"})
        request, covered = container.market_evidence.daily_bar_coverage(
            receipt_id,
            snapshot.latest_session,
            tuple(sorted(required)),
        )
        if request.end != snapshot.latest_session or not required.issubset(request.symbols):
            return "stale"
        return "healthy" if covered == required else "stale"
    except (FileNotFoundError, KeyError, LookupError, OSError, RuntimeError, TypeError, ValueError):
        return "stale"


def _corporate_state(
    container: Container,
    latest_receipts: tuple[MarketEvidenceReceiptORM, ...],
    matches: tuple[CorporateActionMatchORM, ...],
) -> str:
    if not latest_receipts or container.market_evidence is None:
        return "unavailable"
    try:
        snapshot = container.data.active_snapshot(DataMode.LIVE)
        universe = container.data.read_frame("universe", DataMode.LIVE)
        required = set(universe["ticker"].astype(str).str.upper())
        portfolio = container.portfolios.default(DataMode.LIVE)
        if portfolio is not None:
            required.update(str(item["ticker"]).upper() for item in portfolio.get("positions", ()))
        required.update({"SPY", "QQQ"})
        valid_providers: set[str] = set()
        expected = {"alpaca_corporate_actions", "massive_corporate_actions"}
        for receipt in latest_receipts:
            if receipt.provider not in expected:
                continue
            request = container.market_evidence.request(str(receipt.id))
            if (
                request.kind == "corporate_actions"
                and request.start <= snapshot.latest_session <= request.end
                and required.issubset(request.symbols)
            ):
                valid_providers.add(str(receipt.provider))
        if not valid_providers:
            return "unavailable"
        if valid_providers != expected:
            return "partial"
        current_matches = tuple(
            item for item in matches if item.effective_date == snapshot.latest_session
        )
        latest_matches: dict[tuple[str, str, object], CorporateActionMatchORM] = {}
        for index, item in enumerate(current_matches):
            key = (
                str(getattr(item, "ticker", "")),
                str(getattr(item, "action_type", "")),
                item.effective_date,
            )
            current = latest_matches.get(key)
            order = (
                getattr(item, "created_at", datetime.min),
                str(getattr(item, "checksum", index)),
            )
            current_order = (
                datetime.min if current is None else getattr(current, "created_at", datetime.min),
                "" if current is None else str(getattr(current, "checksum", "")),
            )
            if current is None or order > current_order:
                latest_matches[key] = item
        if any(
            item.status not in {"confirmed", "confirmed_primary"}
            for item in latest_matches.values()
        ):
            return "partial"
        return "healthy"
    except (FileNotFoundError, KeyError, LookupError, OSError, RuntimeError, TypeError, ValueError):
        return "stale"


@router.get("/status", response_model=OperationsStatusRead)
def status(container: Container = Depends(get_container)) -> dict[str, object]:
    now = datetime.now(UTC)
    runtime = container.operations.status(now)
    with container.database.session_factory() as session:
        latest_receipt = session.scalar(
            select(MarketEvidenceReceiptORM)
            .where(
                MarketEvidenceReceiptORM.provider == "alpaca_sip",
                MarketEvidenceReceiptORM.kind == "daily_bars",
            )
            .order_by(MarketEvidenceReceiptORM.received_at.desc())
            .limit(1)
        )
        corporate_receipt_rows = tuple(
            session.scalars(
                select(MarketEvidenceReceiptORM)
                .where(
                    MarketEvidenceReceiptORM.provider.in_(
                        ("alpaca_corporate_actions", "massive_corporate_actions")
                    ),
                    MarketEvidenceReceiptORM.kind == "corporate_actions",
                )
                .order_by(MarketEvidenceReceiptORM.received_at.desc())
            )
        )
        latest_corporate_by_provider: dict[str, MarketEvidenceReceiptORM] = {}
        for receipt in corporate_receipt_rows:
            latest_corporate_by_provider.setdefault(str(receipt.provider), receipt)
        corporate_receipts = tuple(latest_corporate_by_provider.values())
        matches = tuple(
            session.scalars(
                select(CorporateActionMatchORM).order_by(CorporateActionMatchORM.created_at.desc())
            )
        )
        active = session.get(ActiveStrategyORM, DataMode.LIVE.value)
        observations = (
            ()
            if active is None
            else tuple(
                session.execute(
                    select(
                        SignalBatchORM.id,
                        SignalBatchORM.session,
                        SignalOutcomeORM.outcome_session,
                    )
                    .join(SignalORM, SignalORM.batch_id == SignalBatchORM.id)
                    .join(SignalOutcomeORM, SignalOutcomeORM.signal_id == SignalORM.id)
                    .where(
                        SignalBatchORM.mode == DataMode.LIVE.value,
                        SignalBatchORM.strategy_version_id == active.strategy_version_id,
                        SignalOutcomeORM.horizon == 20,
                    )
                    .distinct()
                )
            )
        )
        observation_count = len(observations)
        shadow_sessions = 0
        if observations:
            calendar = TradingCalendar()
            current = min(item.session for item in observations)
            end = max(item.outcome_session for item in observations)
            shadow_sessions = 1
            while current < end:
                current = calendar.next_session(current)
                shadow_sessions += 1
    sip = _sip_state(container, latest_receipt)
    corporate = _corporate_state(container, corporate_receipts, matches)
    sec = "unavailable"
    try:
        frame = container.data.read_frame("sec_facts", DataMode.LIVE)
        if not frame.empty:
            sec = "healthy"
    except (FileNotFoundError, KeyError, RuntimeError, ValueError):
        pass
    evidence_values = (sip, corporate, sec)
    evidence_state = (
        "healthy"
        if all(item == "healthy" for item in evidence_values)
        else "unavailable"
        if all(item == "unavailable" for item in evidence_values)
        else "partial"
    )
    backup_invalid = False
    try:
        latest_backup_status = (
            container.backups.latest_status() if container.backups is not None else None
        )
    except (OSError, ValueError):
        latest_backup_status = None
        backup_invalid = True
    latest_backup = None if latest_backup_status is None else latest_backup_status.manifest
    backup_state = (
        "stale"
        if backup_invalid
        else "unavailable"
        if latest_backup_status is None
        else "stale"
        if latest_backup_status.verified_at is None
        else "healthy"
    )
    limitations: list[str] = []
    if sip != "healthy":
        limitations.append("sip_evidence_unavailable")
    if corporate == "unavailable":
        limitations.append("corporate_action_evidence_unavailable")
    if sec == "unavailable":
        limitations.append("sec_evidence_unavailable")
    if backup_state != "healthy":
        limitations.append("backup_unavailable")
    if observation_count < 20 or shadow_sessions < 63:
        limitations.append("observations_immature")
    current = runtime.current_run
    return {
        "service": "running",
        "runner": runtime.runner,
        "last_completed_session": runtime.last_completed_session,
        "current_run": None
        if current is None
        else {
            "id": current.id,
            "target_session": current.target_session,
            "status": current.status,
            "phases": list(current.phases),
        },
        "next_due_at": runtime.next_due_at,
        "evidence": {
            "state": evidence_state,
            "sip": sip,
            "corporate_actions": corporate,
            "sec": sec,
            "latest_receipt_at": _utc(
                None if latest_receipt is None else latest_receipt.received_at
            ),
        },
        "backup": {
            "state": backup_state,
            "latest_backup_id": None if latest_backup is None else latest_backup.backup_id,
            "last_verified_at": _utc(
                None if latest_backup_status is None else latest_backup_status.verified_at
            ),
        },
        "maturity": {
            "monthly_observations": observation_count,
            "monthly_required": 20,
            "shadow_sessions": shadow_sessions,
            "shadow_required": 63,
        },
        "limitations": limitations,
        "generated_at": now,
    }
