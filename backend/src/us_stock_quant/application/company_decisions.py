from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

from sqlalchemy import select

from us_stock_quant.domain.models import DataMode
from us_stock_quant.infrastructure.database import Database
from us_stock_quant.infrastructure.orm import (
    ActiveStrategyORM,
    CapitalReadinessAssessmentORM,
    DataSnapshotORM,
    DecisionReadinessAssessmentORM,
    TodayDecisionExecutionPlanORM,
)
from us_stock_quant.infrastructure.repositories import ResearchUnitOfWork
from us_stock_quant.infrastructure.research_repositories import TodayDecisionRecord

from .services import TodayDecisionService

_TICKER = re.compile(r"[A-Z][A-Z0-9-]{0,15}\Z")


def _ticker(value: object) -> str:
    if type(value) is not str:
        raise ValueError("ticker is invalid")
    result = value.strip().upper().replace(".", "-")
    if _TICKER.fullmatch(result) is None:
        raise ValueError("ticker is invalid")
    return result


def _plain(value: object) -> Any:
    if isinstance(value, Mapping):
        return {str(key): _plain(item) for key, item in value.items()}
    if isinstance(value, tuple):
        return [_plain(item) for item in value]
    return value


class CompanyDecisionService:
    """Reads immutable company decisions without recomputing an official action."""

    def __init__(self, database: Database, portfolios, stocks) -> None:  # type: ignore[no-untyped-def]
        self.database = database
        self.portfolios = portfolios
        self.stocks = stocks

    @staticmethod
    def _action(record: TodayDecisionRecord, ticker: str) -> Mapping[str, object] | None:
        actions = record.decision_json["actions"]
        assert isinstance(actions, tuple)
        return next((item for item in actions if item["ticker"] == ticker), None)

    def _record(self, decision_id: str) -> TodayDecisionRecord:
        if type(decision_id) is not str or not decision_id.strip() or len(decision_id) > 64:
            raise KeyError("decision")
        with ResearchUnitOfWork(self.database) as unit:
            record = unit.today_decisions.get(decision_id.strip())
        if record is None or record.schema_version != 2:
            raise KeyError("decision")
        return record

    def _history(self, ticker: str) -> list[dict[str, object]]:
        with ResearchUnitOfWork(self.database) as unit:
            records = unit.today_decisions.list_for_ticker(ticker, limit=50)
        result: list[dict[str, object]] = []
        previous: tuple[object, ...] | None = None
        for record in records:
            action = self._action(record, ticker)
            if action is None:
                continue
            identity = (
                action["action"],
                action["reason_code"],
                action["target_weight"],
                record.portfolio_id,
            )
            if identity == previous:
                continue
            previous = identity
            result.append(
                {
                    "decision_id": record.id,
                    "schema_version": record.schema_version,
                    "session": record.session.isoformat(),
                    "generated_at": record.created_at.isoformat(),
                    "action": action["action"],
                    "reason_code": action["reason_code"],
                    "target_weight": action["target_weight"],
                    "target_shares": action.get("target_shares"),
                    "dollar_delta": action.get("dollar_delta"),
                    "portfolio_id": record.portfolio_id,
                }
            )
            if len(result) == 5:
                break
        return result

    def _capital_evidence_state(self, checksum: str) -> str:
        with self.database.session_factory() as session:
            state = session.scalar(
                select(CapitalReadinessAssessmentORM.state).where(
                    CapitalReadinessAssessmentORM.checksum == checksum
                )
            )
        return "unavailable" if state is None else str(state)

    def _read_model(
        self,
        record: TodayDecisionRecord,
        action: Mapping[str, object],
        *,
        execution_plan_id: str | None = None,
    ) -> dict[str, object]:
        decision = record.decision_json
        evidence = action["evidence"]
        assert isinstance(evidence, Mapping)
        official = _plain(action)
        readiness, execution_plan, recommendation = self._execution_authority(
            record.id,
            str(action["ticker"]),
            execution_plan_id=execution_plan_id,
        )
        factor_details = official.get("factor_details")
        group_scores = (
            factor_details.get("group_scores") if isinstance(factor_details, dict) else None
        )
        official.update(
            {
                "research_target_shares": official.get("target_shares"),
                "research_target_notional": official.get("target_value"),
                "factor_availability": {
                    group: isinstance(group_scores, dict) and group_scores.get(group) is not None
                    for group in ("momentum", "quality", "value", "risk")
                },
                "executable_shares": (
                    None if recommendation is None else recommendation.get("executable_shares")
                ),
                "executable_notional": (
                    None if recommendation is None else recommendation.get("executable_notional")
                ),
                "executable_side": (
                    None if recommendation is None else recommendation.get("executable_side")
                ),
                "execution_reason_codes": (
                    []
                    if recommendation is None
                    else list(recommendation.get("execution_reason_codes") or [])
                ),
                "risk_exit": (
                    official.get("risk_exit")
                    if recommendation is None
                    else recommendation.get("risk_exit")
                ),
                "planned_max_loss": (
                    None if recommendation is None else recommendation.get("planned_max_loss")
                ),
                "risk_budget": (
                    None if recommendation is None else recommendation.get("risk_budget")
                ),
                "kelly_cap": (None if recommendation is None else recommendation.get("kelly_cap")),
            }
        )
        portfolio_summary = _plain(decision["portfolio_summary"])
        rebalance = _plain(decision["rebalance"])
        evidence_states = (evidence["news_state"], evidence["ai_state"])
        limitations = [
            code
            for state, code in zip(
                evidence_states,
                ("news_evidence_unavailable", "ai_research_evidence_unavailable"),
                strict=True,
            )
            if state == "unavailable"
        ]
        return {
            "authority": {
                "decision_id": record.id,
                "schema_version": record.schema_version,
                "snapshot_id": record.snapshot_id,
                "strategy_version_id": record.strategy_version_id,
                "portfolio_id": record.portfolio_id,
                "portfolio_checksum": record.portfolio_checksum,
                "capital_evidence_checksum": record.capital_evidence_checksum,
                "mode": record.mode.value,
                "session": record.session.isoformat(),
                "generated_at": record.created_at.isoformat(),
                "checksum": record.checksum,
            },
            "decision_readiness": readiness,
            "execution_plan": execution_plan,
            "company": {
                "ticker": action["ticker"],
                "name": action["company_name"],
                "sector": action["sector"],
                "current_holding": action["current_holding"],
            },
            "official_decision": official,
            "portfolio_impact": {
                "portfolio_summary": portfolio_summary,
                "rebalance": rebalance,
                "current_value": action["current_value"],
                "target_value": action["target_value"],
                "dollar_delta": action["dollar_delta"],
                "current_weight": action["current_weight"],
                "target_weight": action["target_weight"],
            },
            "price_and_factors": {
                "session": action["price_session"],
                "source": action["price_source"],
                "price": action["current_price"],
                "rank": action["rank"],
                "score": action["score"],
                "coverage": action["coverage"],
                "positive_drivers": _plain(action["positive_drivers"]),
                "risk_driver": action["risk_driver"],
                "factor_contributions": _plain(action.get("factor_contributions", ())),
                "factor_details": _plain(action.get("factor_details")),
            },
            "strategy_evidence": {
                "strategy_version_id": record.strategy_version_id,
                "capital_evidence_checksum": record.capital_evidence_checksum,
                "capital_evidence_state": self._capital_evidence_state(
                    record.capital_evidence_checksum
                ),
                "state": "bound",
            },
            "news_evidence": {"state": evidence["news_state"]},
            "ai_research_evidence": {"state": evidence["ai_state"]},
            "history": self._history(str(action["ticker"])),
            "data_health": {
                "state": "available" if not limitations else "partial",
                "limitations": limitations,
            },
        }

    def _execution_authority(
        self,
        decision_id: str,
        ticker: str,
        *,
        execution_plan_id: str | None,
    ) -> tuple[
        dict[str, object] | None,
        dict[str, object] | None,
        dict[str, object] | None,
    ]:
        query = (
            select(TodayDecisionExecutionPlanORM, DecisionReadinessAssessmentORM)
            .join(
                DecisionReadinessAssessmentORM,
                DecisionReadinessAssessmentORM.id
                == TodayDecisionExecutionPlanORM.readiness_assessment_id,
            )
            .where(TodayDecisionExecutionPlanORM.decision_id == decision_id)
        )
        if execution_plan_id is not None:
            query = query.where(TodayDecisionExecutionPlanORM.id == execution_plan_id)
        else:
            query = query.order_by(TodayDecisionExecutionPlanORM.created_at.desc()).limit(1)
        with self.database.session_factory() as session:
            selected = session.execute(query).first()
        if selected is None:
            if execution_plan_id is not None:
                raise KeyError("execution_plan")
            return None, None, None
        plan, assessment = selected
        recommendation = next(
            (
                item
                for item in plan.recommendations_json
                if isinstance(item, dict) and item.get("ticker") == ticker
            ),
            None,
        )
        readiness = {
            "policy_version": assessment.policy_version,
            "state": assessment.state,
            "capital_state": assessment.capital_state,
            "reason_codes": list(assessment.reason_codes_json),
            "missing_factor_groups": list(assessment.missing_factor_groups_json),
            "checksum": assessment.checksum,
            "authority": _plain(assessment.authority_json),
            "created_at": assessment.created_at.isoformat(),
        }
        authority = {
            "id": plan.id,
            "checksum": plan.checksum,
            "account_id": plan.account_id,
            "account_snapshot_id": plan.account_snapshot_id,
            "execution_profile_id": plan.execution_profile_id,
            "price_snapshot_id": plan.price_snapshot_id,
            "created_at": plan.created_at.isoformat(),
        }
        return readiness, authority, recommendation

    def get(
        self,
        decision_id: str,
        ticker: str,
        *,
        execution_plan_id: str | None = None,
    ) -> dict[str, object]:
        normalized = _ticker(ticker)
        record = self._record(decision_id)
        action = self._action(record, normalized)
        if action is None:
            raise KeyError(normalized)
        return self._read_model(record, action, execution_plan_id=execution_plan_id)

    def current(self, ticker: str) -> dict[str, object]:
        normalized = _ticker(ticker)
        portfolio = self.portfolios.default(DataMode.LIVE)
        record: TodayDecisionRecord | None = None
        if portfolio is not None:
            checksum = TodayDecisionService._portfolio_checksum(portfolio)
            with ResearchUnitOfWork(self.database) as unit:
                candidate = unit.today_decisions.latest_v2(portfolio_id=str(portfolio["id"]))
            with self.database.session_factory() as session:
                active_snapshot_id = session.scalar(
                    select(DataSnapshotORM.id).where(
                        DataSnapshotORM.mode == "live", DataSnapshotORM.active.is_(True)
                    )
                )
                active_strategy_id = session.scalar(
                    select(ActiveStrategyORM.strategy_version_id).where(
                        ActiveStrategyORM.mode == "live"
                    )
                )
            if (
                candidate is not None
                and candidate.portfolio_checksum == checksum
                and candidate.snapshot_id == active_snapshot_id
                and candidate.strategy_version_id == active_strategy_id
            ):
                record = candidate
        if record is not None:
            action = self._action(record, normalized)
            if action is not None:
                return self._read_model(record, action)
        detail = self.stocks.detail(normalized, DataMode.LIVE)
        screening = detail.get("screening")
        return {
            "authority": None,
            "decision_readiness": None,
            "execution_plan": None,
            "company": {
                "ticker": normalized,
                "name": detail["name"],
                "sector": detail["sector"],
                "current_holding": False,
            },
            "official_decision": None,
            "portfolio_impact": None,
            "price_and_factors": {
                "session": str(detail["session"]),
                "source": "latest_adjusted_close",
                "price": detail["price"],
                "rank": screening.get("rank") if isinstance(screening, Mapping) else None,
                "score": (screening.get("total_score") if isinstance(screening, Mapping) else None),
                "coverage": (
                    screening.get("factor_coverage") if isinstance(screening, Mapping) else None
                ),
                "positive_drivers": (
                    list(screening.get("positive_drivers", []))
                    if isinstance(screening, Mapping)
                    else []
                ),
                "risk_driver": (
                    screening.get("risk_driver") if isinstance(screening, Mapping) else None
                ),
                "factor_contributions": (
                    _plain(screening.get("factor_contributions", ()))
                    if isinstance(screening, Mapping)
                    else []
                ),
                "factor_details": (
                    {
                        "group_scores": {
                            "momentum": screening.get("momentum_score"),
                            "quality": screening.get("quality_score"),
                            "value": screening.get("value_score"),
                            "risk": screening.get("risk_score"),
                        },
                        "reason_codes": [],
                    }
                    if isinstance(screening, Mapping)
                    and all(
                        key in screening
                        for key in (
                            "momentum_score",
                            "quality_score",
                            "value_score",
                            "risk_score",
                        )
                    )
                    else None
                ),
            },
            "strategy_evidence": {
                "strategy_version_id": None,
                "capital_evidence_checksum": None,
                "capital_evidence_state": "unavailable",
                "state": "unavailable",
            },
            "news_evidence": {"state": "unavailable"},
            "ai_research_evidence": {"state": "unavailable"},
            "history": self._history(normalized),
            "data_health": {
                "state": "decision_unavailable",
                "limitations": ["current_personalized_decision_unavailable"],
            },
        }


__all__ = ["CompanyDecisionService"]
