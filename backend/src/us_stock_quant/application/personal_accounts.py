from __future__ import annotations

import hashlib
import json
from datetime import UTC, date, datetime
from decimal import Decimal, InvalidOperation
from uuid import uuid4

from sqlalchemy import select

from us_stock_quant.application.account_imports import AccountImportService
from us_stock_quant.domain.account_ledger import AccountTransaction, TransactionType
from us_stock_quant.domain.account_performance import (
    ValuationPeriod,
    money_weighted_return,
    time_weighted_return,
)
from us_stock_quant.domain.decision_readiness import (
    CapitalState,
    DecisionReadinessInputs,
    DecisionReadinessState,
    assess_decision_readiness,
)
from us_stock_quant.domain.execution_profile import ExecutionProfile, ShareMode
from us_stock_quant.domain.execution_sizing import (
    PositionInput,
    SizingRequest,
    size_manual_actions,
)
from us_stock_quant.domain.research_protocol import REFERENCE_BASELINE_STRATEGY_ID
from us_stock_quant.infrastructure.account_repositories import AccountRepository
from us_stock_quant.infrastructure.database import Database
from us_stock_quant.infrastructure.orm import (
    BacktestORM,
    BacktestScenarioORM,
    BacktestScenarioPartitionORM,
    DecisionReadinessAssessmentORM,
    FactorVersionORM,
    PortfolioORM,
    PositionORM,
    StrategyBacktestTrialCompletionORM,
    StrategyBacktestTrialORM,
    StrategyEvidenceORM,
    StrategyVersionFactorORM,
    TodayDecisionExecutionPlanORM,
    TodayDecisionORM,
    TodayDecisionReadinessLinkORM,
)


def _promotion_gates_passed(gates: object, expected_checksum: str) -> bool:
    if not isinstance(gates, list) or not gates:
        return False
    if any(not isinstance(gate, dict) or gate.get("state") != "passed" for gate in gates):
        return False
    try:
        checksum = hashlib.sha256(
            json.dumps(
                gates,
                ensure_ascii=False,
                allow_nan=False,
                sort_keys=True,
                separators=(",", ":"),
            ).encode("utf-8")
        ).hexdigest()
    except (TypeError, ValueError):
        return False
    return checksum == expected_checksum


class PersonalAccountService:
    def __init__(self, database: Database) -> None:
        self.database = database
        self.repository = AccountRepository(database)
        self.imports = AccountImportService(database)

    def create_account(
        self,
        name: str,
        *,
        portfolio_id: str | None = None,
        activate_legacy: bool = False,
    ) -> dict[str, object]:
        legacy = (
            self._legacy_activation_inputs(portfolio_id)
            if portfolio_id is not None and activate_legacy
            else None
        )
        if portfolio_id is not None:
            existing = self.repository.account_for_portfolio(portfolio_id)
            if existing is not None:
                return existing
        account = self.repository.create_account(name, portfolio_id=portfolio_id)
        if legacy is not None:
            portfolio, positions = legacy
            self._activate_legacy(str(account["id"]), portfolio, positions)
        return account

    def _legacy_activation_inputs(
        self, portfolio_id: str
    ) -> tuple[PortfolioORM, tuple[PositionORM, ...]]:
        with self.database.session_factory() as session:
            portfolio = session.get(PortfolioORM, portfolio_id)
            if portfolio is None:
                raise ValueError("portfolio was not found")
            positions = tuple(
                session.scalars(
                    select(PositionORM)
                    .where(PositionORM.portfolio_id == portfolio_id)
                    .order_by(PositionORM.ticker)
                ).all()
            )
            missing = [item.ticker for item in positions if item.cost_basis is None]
            if missing:
                raise ValueError(
                    "cost basis is required before activating legacy positions: "
                    + ", ".join(missing)
                )
            return portfolio, positions

    def _activate_legacy(
        self,
        account_id: str,
        portfolio: PortfolioORM,
        positions: tuple[PositionORM, ...],
    ) -> None:
        portfolio_id = portfolio.id
        occurred_at = portfolio.updated_at
        if occurred_at.tzinfo is None:
            occurred_at = occurred_at.replace(tzinfo=UTC)
        sequence = self.repository.next_sequence(account_id)
        if portfolio.cash_balance_cents is not None and portfolio.cash_balance_cents > 0:
            self.repository.append_transaction(
                AccountTransaction(
                    id=f"tx-{uuid4().hex}",
                    account_id=account_id,
                    sequence=sequence,
                    occurred_at=occurred_at,
                    type=TransactionType.OPENING_CASH,
                    amount=Decimal(portfolio.cash_balance_cents) / Decimal("100"),
                    currency="USD",
                ),
                idempotency_key=f"legacy-opening-cash:{portfolio_id}",
                metadata={"source": "legacy_portfolio_activation"},
            )
            sequence += 1
        for position in positions:
            assert position.cost_basis is not None
            self.repository.append_transaction(
                AccountTransaction(
                    id=f"tx-{uuid4().hex}",
                    account_id=account_id,
                    sequence=sequence,
                    occurred_at=occurred_at,
                    type=TransactionType.OPENING_POSITION,
                    ticker=position.ticker,
                    quantity=Decimal(str(position.shares)),
                    price=Decimal(str(position.cost_basis)),
                    currency="USD",
                ),
                idempotency_key=f"legacy-opening-position:{portfolio_id}:{position.ticker}",
                metadata={"source": "legacy_portfolio_activation"},
            )
            sequence += 1

    def append_transaction(
        self,
        account_id: str,
        *,
        transaction_type: TransactionType,
        occurred_at: datetime,
        idempotency_key: str,
        ticker: str | None = None,
        quantity: Decimal | None = None,
        price: Decimal | None = None,
        amount: Decimal | None = None,
        reversal_of: str | None = None,
        execution_plan_id: str | None = None,
    ) -> dict[str, object]:
        execution_binding = self._execution_binding(
            account_id,
            execution_plan_id=execution_plan_id,
            transaction_type=transaction_type,
            ticker=ticker,
        )
        identity = hashlib.sha256(f"{account_id}:{idempotency_key}".encode()).hexdigest()
        transaction = AccountTransaction(
            id=f"tx-{identity[:32]}",
            account_id=account_id,
            sequence=self.repository.next_sequence(account_id),
            occurred_at=occurred_at,
            type=transaction_type,
            ticker=ticker,
            quantity=quantity,
            price=price,
            amount=amount,
            currency="USD",
            reversal_of=reversal_of,
        )
        return self.repository.append_transaction(
            transaction,
            idempotency_key=idempotency_key,
            metadata={
                "source": "manual",
                **({} if execution_binding is None else {"execution_binding": execution_binding}),
            },
        )

    def _execution_binding(
        self,
        account_id: str,
        *,
        execution_plan_id: str | None,
        transaction_type: TransactionType,
        ticker: str | None,
    ) -> dict[str, object] | None:
        if execution_plan_id is None:
            return None
        if transaction_type not in {TransactionType.BUY, TransactionType.SELL}:
            raise ValueError("only buy or sell transactions can bind an execution plan")
        normalized_ticker = "" if ticker is None else ticker.strip().upper().replace(".", "-")
        with self.database.session_factory() as session:
            plan = session.get(TodayDecisionExecutionPlanORM, execution_plan_id)
            if plan is None or plan.account_id != account_id:
                raise ValueError("execution plan does not belong to this account")
            readiness = session.get(DecisionReadinessAssessmentORM, plan.readiness_assessment_id)
            if (
                readiness is None
                or readiness.state != DecisionReadinessState.MANUAL_ACTIONABLE.value
                or plan.account_snapshot_id is None
                or plan.execution_profile_id is None
            ):
                raise ValueError("execution plan is not manually actionable")
            recommendation = next(
                (
                    item
                    for item in plan.recommendations_json
                    if str(item.get("ticker", "")).upper() == normalized_ticker
                ),
                None,
            )
            if recommendation is None:
                raise ValueError("execution plan has no recommendation for this ticker")
            side = recommendation.get("executable_side")
            shares = recommendation.get("executable_shares")
            notional = recommendation.get("executable_notional")
            if (
                side != transaction_type.value
                or shares is None
                or notional is None
                or Decimal(str(shares)) <= 0
            ):
                raise ValueError("transaction does not match an executable recommendation")
            return {
                "execution_plan_id": plan.id,
                "execution_plan_checksum": plan.checksum,
                "decision_id": plan.decision_id,
                "ticker": normalized_ticker,
                "side": str(side),
                "recommended_quantity": str(shares),
                "recommended_notional": str(notional),
            }

    def reconciliation(self, account_id: str) -> dict[str, object]:
        transactions = self.repository.list_transactions(account_id)
        reversed_ids = self.repository.ledger(account_id).reversed_transaction_ids
        groups: dict[tuple[str, str, str], dict[str, object]] = {}
        unbound = 0
        for item in transactions:
            if item["id"] in reversed_ids or item["type"] not in {"buy", "sell"}:
                continue
            metadata = item.get("metadata")
            binding = metadata.get("execution_binding") if isinstance(metadata, dict) else None
            if not isinstance(binding, dict):
                unbound += 1
                continue
            key = (
                str(binding["execution_plan_id"]),
                str(binding["ticker"]),
                str(binding["side"]),
            )
            group = groups.setdefault(
                key,
                {
                    "execution_plan_id": key[0],
                    "decision_id": str(binding["decision_id"]),
                    "ticker": key[1],
                    "side": key[2],
                    "recommended_quantity": Decimal(str(binding["recommended_quantity"])),
                    "recommended_notional": Decimal(str(binding["recommended_notional"])),
                    "actual_quantity": Decimal("0"),
                    "actual_notional": Decimal("0"),
                    "transaction_ids": [],
                },
            )
            quantity = Decimal(str(item["quantity"] or "0"))
            price = Decimal(str(item["price"] or "0"))
            group["actual_quantity"] += quantity  # type: ignore[operator]
            group["actual_notional"] += quantity * price  # type: ignore[operator]
            group["transaction_ids"].append(str(item["id"]))  # type: ignore[union-attr]
        items: list[dict[str, object]] = []
        for group in groups.values():
            recommended_quantity = group["recommended_quantity"]
            recommended_notional = group["recommended_notional"]
            actual_quantity = group["actual_quantity"]
            actual_notional = group["actual_notional"]
            assert isinstance(recommended_quantity, Decimal)
            assert isinstance(recommended_notional, Decimal)
            assert isinstance(actual_quantity, Decimal)
            assert isinstance(actual_notional, Decimal)
            items.append(
                {
                    **{
                        key: value
                        for key, value in group.items()
                        if key
                        not in {
                            "recommended_quantity",
                            "recommended_notional",
                            "actual_quantity",
                            "actual_notional",
                        }
                    },
                    "recommended_quantity": str(recommended_quantity),
                    "recommended_notional": str(recommended_notional),
                    "actual_quantity": str(actual_quantity),
                    "actual_notional": str(actual_notional),
                    "quantity_variance": str(actual_quantity - recommended_quantity),
                    "notional_variance": str(actual_notional - recommended_notional),
                }
            )
        items.sort(
            key=lambda item: (
                str(item["execution_plan_id"]),
                str(item["ticker"]),
                str(item["side"]),
            )
        )
        return {
            "account_id": account_id,
            "bound_trade_count": sum(len(item["transaction_ids"]) for item in items),
            "unbound_trade_count": unbound,
            "items": items,
        }

    def reverse(
        self, account_id: str, transaction_id: str, *, idempotency_key: str
    ) -> dict[str, object]:
        return self.append_transaction(
            account_id,
            transaction_type=TransactionType.REVERSAL,
            occurred_at=datetime.now(UTC),
            idempotency_key=idempotency_key,
            reversal_of=transaction_id,
        )

    def ledger_json(self, account_id: str) -> dict[str, object]:
        state = self.repository.ledger(account_id)
        transactions = self.repository.list_transactions(account_id)
        canonical = {
            "account_id": account_id,
            "transactions": [
                {
                    key: (value.isoformat() if isinstance(value, datetime) else value)
                    for key, value in item.items()
                    if key != "created_at"
                }
                for item in transactions
            ],
        }
        checksum = hashlib.sha256(
            json.dumps(canonical, sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest()
        return {
            "account_id": account_id,
            "snapshot_id": f"ledger-{checksum[:24]}",
            "checksum": checksum,
            "cash": str(state.cash),
            "positions": [
                {
                    "ticker": position.ticker,
                    "quantity": str(position.quantity),
                    "average_cost": str(position.average_cost),
                }
                for position in sorted(state.positions.values(), key=lambda item: item.ticker)
            ],
            "realized_profit": str(state.realized_profit),
            "fees": str(state.fees),
            "taxes": str(state.taxes),
            "reversed_transaction_ids": sorted(state.reversed_transaction_ids),
            "transaction_count": len(transactions),
        }

    def performance(self, account_id: str) -> dict[str, object]:
        ledger = self.ledger_json(account_id)
        transactions = self.repository.list_transactions(account_id)
        snapshots = self.repository.list_daily_snapshots(account_id)
        latest_by_session = {item["session"]: item for item in snapshots}
        complete = [
            item
            for item in latest_by_session.values()
            if isinstance(item.get("state"), dict)
            and item["state"].get("valuation_state") == "complete"  # type: ignore[union-attr]
        ]
        limitations: list[str] = []
        twr = None
        mwr = None
        benchmark_return = None
        if len(complete) < 2:
            limitations.append("daily_valuation_history_insufficient")
        else:
            periods: list[ValuationPeriod] = []
            for previous, current in zip(complete, complete[1:], strict=False):
                previous_state = previous["state"]
                current_state = current["state"]
                assert isinstance(previous_state, dict)
                assert isinstance(current_state, dict)
                beginning_value = Decimal(str(previous_state["total_value"]))
                ending_value = Decimal(str(current_state["total_value"]))
                if beginning_value <= 0:
                    if "non_positive_beginning_value" not in limitations:
                        limitations.append("non_positive_beginning_value")
                    continue
                if ending_value < 0:
                    if "negative_ending_value" not in limitations:
                        limitations.append("negative_ending_value")
                    continue
                external_flow = self._external_flow_between(
                    transactions,
                    previous["session"],  # type: ignore[arg-type]
                    current["session"],  # type: ignore[arg-type]
                )
                periods.append(
                    ValuationPeriod(
                        beginning_value=beginning_value,
                        external_flow=external_flow,
                        ending_value=ending_value,
                    )
                )
            if len(periods) == len(complete) - 1:
                twr = time_weighted_return(periods)
            first_state = complete[0]["state"]
            last_state = complete[-1]["state"]
            assert isinstance(first_state, dict)
            assert isinstance(last_state, dict)
            first_benchmark = first_state.get("benchmark_price")
            last_benchmark = last_state.get("benchmark_price")
            if first_benchmark is not None and last_benchmark is not None:
                first_value = Decimal(str(first_benchmark))
                if first_value > 0:
                    benchmark_return = float(
                        Decimal(str(last_benchmark)) / first_value - Decimal("1")
                    )
            mwr_flows = self._money_weighted_cash_flows(
                transactions,
                last_session=complete[-1]["session"],  # type: ignore[arg-type]
                ending_value=Decimal(str(last_state["total_value"])),
            )
            mwr = money_weighted_return(mwr_flows)
            if mwr is None:
                limitations.append("money_weighted_return_unavailable")
        state = "available" if twr is not None else "insufficient_history"
        return {
            "account_id": account_id,
            "state": state,
            "cash": ledger["cash"],
            "realized_profit": ledger["realized_profit"],
            "fees": ledger["fees"],
            "taxes": ledger["taxes"],
            "time_weighted_return": twr,
            "money_weighted_return": mwr,
            "benchmark_return": benchmark_return,
            "snapshot_count": len(complete),
            "limitations": limitations,
        }

    @staticmethod
    def _external_flow_between(
        transactions: tuple[dict[str, object], ...],
        start: date,
        end: date,
    ) -> Decimal:
        total = Decimal("0")
        for item in transactions:
            occurred_at = item["occurred_at"]
            assert isinstance(occurred_at, datetime)
            if not start < occurred_at.date() <= end:
                continue
            amount = Decimal(str(item["amount"] or "0"))
            if item["type"] in {"opening_cash", "deposit"}:
                total += amount
            elif item["type"] == "opening_position":
                total += Decimal(str(item["quantity"] or "0")) * Decimal(str(item["price"] or "0"))
            elif item["type"] == "withdrawal":
                total -= amount
        return total

    @staticmethod
    def _money_weighted_cash_flows(
        transactions: tuple[dict[str, object], ...],
        *,
        last_session: date,
        ending_value: Decimal,
    ) -> tuple[tuple[date, Decimal], ...]:
        flows: list[tuple[date, Decimal]] = []
        for item in transactions:
            occurred_at = item["occurred_at"]
            assert isinstance(occurred_at, datetime)
            if occurred_at.date() > last_session:
                continue
            amount = Decimal(str(item["amount"] or "0"))
            if item["type"] in {"opening_cash", "deposit"}:
                flows.append((occurred_at.date(), -amount))
            elif item["type"] == "opening_position":
                quantity = Decimal(str(item["quantity"] or "0"))
                price = Decimal(str(item["price"] or "0"))
                flows.append((occurred_at.date(), -(quantity * price)))
            elif item["type"] == "withdrawal":
                flows.append((occurred_at.date(), amount))
        flows.append((last_session, ending_value))
        return tuple(flows)

    def save_execution_profile(
        self, account_id: str, values: dict[str, object]
    ) -> dict[str, object]:
        profile = ExecutionProfile.create(
            account_id=account_id,
            share_mode=ShareMode(str(values["share_mode"])),
            quantity_increment=Decimal(str(values["quantity_increment"])),
            minimum_order_notional=Decimal(str(values["minimum_order_notional"])),
            cash_buffer_ratio=Decimal(str(values["cash_buffer_ratio"])),
            rebalance_band_ratio=Decimal(str(values["rebalance_band_ratio"])),
            fee_fixed=Decimal(str(values["fee_fixed"])),
            fee_rate=Decimal(str(values["fee_rate"])),
            allow_unsettled_sale_proceeds=bool(values["allow_unsettled_sale_proceeds"]),
            single_trade_risk_ratio=Decimal(
                str(values.get("single_trade_risk_ratio", Decimal("0.02")))
            ),
            daily_loss_halt_ratio=Decimal(
                str(values.get("daily_loss_halt_ratio", Decimal("0.05")))
            ),
        )
        return self.repository.save_execution_profile(profile)

    def enrich_today(self, result: dict[str, object]) -> dict[str, object]:
        actions = [
            item
            for group in (result.get("actions", []), result.get("holds", []))
            if isinstance(group, list)
            for item in group
            if isinstance(item, dict)
        ]
        portfolio = result.get("portfolio")
        portfolio_id = (
            str(portfolio.get("id"))
            if isinstance(portfolio, dict) and portfolio.get("id")
            else None
        )
        account = self._account_for_portfolio(portfolio_id)
        ledger = None if account is None else self.ledger_json(str(account["id"]))
        profile = (
            None
            if account is None
            else self.repository.active_execution_profile(str(account["id"]))
        )
        prices = {
            str(item["ticker"]): Decimal(str(item["current_price"]))
            for item in actions
            if item.get("ticker") not in {None, "CASH"} and item.get("current_price") is not None
        }
        account_snapshot = (
            None
            if account is None or ledger is None
            else self._record_daily_snapshot(result, account, ledger, prices)
        )
        strategy_version_id = result.get("strategy_version_id")
        snapshot_id = None if result.get("snapshot_id") is None else str(result["snapshot_id"])
        backtest_id, formal_validation_passed = self._formal_backtest_authority(
            None if strategy_version_id is None else str(strategy_version_id),
            snapshot_id,
        )
        required_groups = self._required_factor_groups(
            None if strategy_version_id is None else str(strategy_version_id)
        )
        available_groups = self._available_factor_groups(result, actions)
        target_weights_complete = self._target_weights_complete(actions)
        status = result.get("status")
        data_state = status.get("state") if isinstance(status, dict) else None
        capital = result.get("capital_evidence")
        capital_value = capital.get("state") if isinstance(capital, dict) else None
        capital_state = (
            CapitalState.CAPITAL_REFERENCE_READY
            if capital_value == "capital_reference_ready"
            else CapitalState.HISTORICALLY_QUALIFIED
            if capital_value == "historically_qualified"
            else CapitalState.IMMATURE
        )
        assessment = assess_decision_readiness(
            DecisionReadinessInputs(
                mode=str(result.get("mode", "live")),
                data_snapshot_id=snapshot_id,
                primary_evidence_fresh=data_state in {"fresh", "partial"},
                required_factor_groups=required_groups,
                available_factor_groups=available_groups,
                target_weights_complete=target_weights_complete,
                formal_strategy_version_id=(
                    None if strategy_version_id is None else str(strategy_version_id)
                ),
                formal_strategy_is_reference=(
                    strategy_version_id == REFERENCE_BASELINE_STRATEGY_ID
                ),
                formal_backtest_id=backtest_id,
                promotion_gates_passed=formal_validation_passed,
                account_snapshot_id=(
                    None
                    if account_snapshot is None
                    or account_snapshot["state"].get("valuation_state") != "complete"  # type: ignore[union-attr]
                    else str(account_snapshot["id"])
                ),
                execution_profile_id=None if profile is None else profile.id,
                capital_state=capital_state,
            )
        )
        readiness_assessment_id = self._persist_readiness(result.get("decision_id"), assessment)
        orders_by_ticker: dict[str, object] = {}
        sizing_reasons: tuple[str, ...] = ()
        opening_equity: Decimal | None = None
        current_equity: Decimal | None = None
        if account is not None and account_snapshot is not None:
            current_state = account_snapshot.get("state")
            if (
                isinstance(current_state, dict)
                and current_state.get("valuation_state") == "complete"
            ):
                current_equity = Decimal(str(current_state["total_value"]))
                same_session = [
                    snapshot
                    for snapshot in self.repository.list_daily_snapshots(str(account["id"]))
                    if snapshot["session"] == account_snapshot["session"]
                    and isinstance(snapshot.get("state"), dict)
                    and snapshot["state"].get("valuation_state") == "complete"  # type: ignore[union-attr]
                ]
                if same_session:
                    opening_equity = Decimal(str(same_session[0]["state"]["total_value"]))  # type: ignore[index]
        if (
            ledger is not None
            and profile is not None
            and assessment.state is DecisionReadinessState.MANUAL_ACTIONABLE
        ):
            targets = {
                str(item["ticker"]): Decimal(str(item["target_weight"]))
                for item in actions
                if item.get("ticker") not in {None, "CASH"}
            }
            sectors = {
                str(item["ticker"]): str(item.get("sector") or "Unknown")
                for item in actions
                if item.get("ticker") not in {None, "CASH"}
            }
            risk_exits = {
                str(item["ticker"]): Decimal(str(item["risk_exit"]))
                for item in actions
                if item.get("ticker") not in {None, "CASH"} and item.get("risk_exit") is not None
            }
            capital_payload = result.get("capital_evidence")
            raw_kelly = (
                capital_payload.get("kelly_cap") if isinstance(capital_payload, dict) else None
            )
            kelly_caps = (
                {} if raw_kelly is None else {ticker: Decimal(str(raw_kelly)) for ticker in targets}
            )
            sizing = size_manual_actions(
                SizingRequest(
                    readiness=assessment.state,
                    settled_cash=Decimal(str(ledger["cash"])),
                    positions=tuple(
                        PositionInput(str(item["ticker"]), Decimal(str(item["quantity"])))
                        for item in ledger["positions"]  # type: ignore[union-attr]
                    ),
                    prices=prices,
                    target_weights=targets,
                    sectors=sectors,
                    profile=profile,
                    risk_exits=risk_exits,
                    kelly_caps=kelly_caps,
                    opening_equity=opening_equity,
                    current_equity=current_equity,
                )
            )
            orders_by_ticker = {order.ticker: order for order in sizing.orders}
            sizing_reasons = sizing.reason_codes
        for item in actions:
            item["research_target_shares"] = item.get("target_shares")
            item["research_target_notional"] = item.get("target_value")
            details = item.get("factor_details")
            groups = details.get("group_scores") if isinstance(details, dict) else None
            item["factor_availability"] = {
                group: isinstance(groups, dict) and groups.get(group) is not None
                for group in ("momentum", "quality", "value", "risk")
            }
            order = orders_by_ticker.get(str(item.get("ticker")))
            if order is None:
                item["executable_shares"] = (
                    0.0
                    if assessment.state is DecisionReadinessState.MANUAL_ACTIONABLE
                    and profile is not None
                    else None
                )
                item["executable_notional"] = (
                    0.0
                    if assessment.state is DecisionReadinessState.MANUAL_ACTIONABLE
                    and profile is not None
                    else None
                )
                item["executable_side"] = "hold" if item["executable_shares"] == 0 else None
                item["planned_max_loss"] = None
                item["risk_budget"] = None
                item["kelly_cap"] = None
            else:
                item["executable_shares"] = float(order.quantity)  # type: ignore[union-attr]
                item["executable_notional"] = float(order.notional)  # type: ignore[union-attr]
                item["executable_side"] = order.side  # type: ignore[union-attr]
                item["risk_exit"] = (
                    None if order.risk_exit is None else float(order.risk_exit)  # type: ignore[union-attr]
                )
                item["planned_max_loss"] = (
                    None
                    if order.planned_max_loss is None  # type: ignore[union-attr]
                    else float(order.planned_max_loss)  # type: ignore[union-attr]
                )
                item["risk_budget"] = (
                    None
                    if order.risk_budget is None  # type: ignore[union-attr]
                    else float(order.risk_budget)  # type: ignore[union-attr]
                )
                item["kelly_cap"] = (
                    None if order.kelly_cap is None else float(order.kelly_cap)  # type: ignore[union-attr]
                )
            item["execution_reason_codes"] = list(sizing_reasons)
        execution_plan_id = self._persist_execution_plan(
            result=result,
            assessment_id=readiness_assessment_id,
            assessment_checksum=assessment.checksum,
            account_id=None if account is None else str(account["id"]),
            account_snapshot_id=(None if account_snapshot is None else str(account_snapshot["id"])),
            execution_profile_id=None if profile is None else profile.id,
            actions=actions,
        )
        enriched = dict(result)
        enriched["execution_plan_id"] = execution_plan_id
        enriched["decision_readiness"] = assessment.to_json()
        enriched["account_authority"] = (
            None
            if account is None
            else {
                "account_id": account["id"],
                "ledger_snapshot_id": None if ledger is None else ledger["snapshot_id"],
                "account_snapshot_id": (
                    None if account_snapshot is None else account_snapshot["id"]
                ),
                "execution_profile_id": None if profile is None else profile.id,
            }
        )
        return enriched

    def _record_daily_snapshot(
        self,
        result: dict[str, object],
        account: dict[str, object],
        ledger: dict[str, object],
        prices: dict[str, Decimal],
    ) -> dict[str, object]:
        positions: list[dict[str, object]] = []
        missing_prices: list[str] = []
        holdings_value = Decimal("0")
        for item in ledger["positions"]:  # type: ignore[union-attr]
            ticker = str(item["ticker"])
            quantity = Decimal(str(item["quantity"]))
            price = prices.get(ticker)
            if price is None:
                missing_prices.append(ticker)
                market_value = None
                unrealized_profit = None
            else:
                market_value = quantity * price
                holdings_value += market_value
                unrealized_profit = market_value - quantity * Decimal(str(item["average_cost"]))
            positions.append(
                {
                    "ticker": ticker,
                    "quantity": str(quantity),
                    "average_cost": str(item["average_cost"]),
                    "price": None if price is None else str(price),
                    "market_value": (None if market_value is None else str(market_value)),
                    "unrealized_profit": (
                        None if unrealized_profit is None else str(unrealized_profit)
                    ),
                }
            )
        cash = Decimal(str(ledger["cash"]))
        market = result.get("market")
        indices = market.get("indices") if isinstance(market, dict) else None
        benchmark_price = indices.get("SPY") if isinstance(indices, dict) else None
        state = {
            "ledger_checksum": ledger["checksum"],
            "price_snapshot_id": result.get("snapshot_id"),
            "cash": str(cash),
            "positions": positions,
            "holdings_value": str(holdings_value),
            "total_value": str(cash + holdings_value),
            "benchmark_price": (None if benchmark_price is None else str(benchmark_price)),
            "valuation_state": (
                "invalid" if cash < 0 else "complete" if not missing_prices else "partial"
            ),
            "missing_prices": missing_prices,
            "limitations": ["negative_settled_cash"] if cash < 0 else [],
        }
        return self.repository.save_daily_snapshot(
            str(account["id"]), date.fromisoformat(str(result["session"])), state
        )

    def _persist_execution_plan(
        self,
        *,
        result: dict[str, object],
        assessment_id: str | None,
        assessment_checksum: str,
        account_id: str | None,
        account_snapshot_id: str | None,
        execution_profile_id: str | None,
        actions: list[dict[str, object]],
    ) -> str | None:
        decision_id = result.get("decision_id")
        price_snapshot_id = result.get("snapshot_id")
        if (
            not isinstance(decision_id, str)
            or not isinstance(price_snapshot_id, str)
            or assessment_id is None
        ):
            return None
        recommendations = [
            {
                "ticker": str(item["ticker"]),
                "research_target_shares": item.get("research_target_shares"),
                "research_target_notional": item.get("research_target_notional"),
                "factor_availability": item.get("factor_availability"),
                "executable_shares": item.get("executable_shares"),
                "executable_notional": item.get("executable_notional"),
                "executable_side": item.get("executable_side"),
                "execution_reason_codes": item.get("execution_reason_codes"),
                "risk_exit": item.get("risk_exit"),
                "planned_max_loss": item.get("planned_max_loss"),
                "risk_budget": item.get("risk_budget"),
                "kelly_cap": item.get("kelly_cap"),
            }
            for item in sorted(actions, key=lambda value: str(value["ticker"]))
        ]
        authority = {
            "decision_id": decision_id,
            "readiness_checksum": assessment_checksum,
            "account_id": account_id,
            "account_snapshot_id": account_snapshot_id,
            "execution_profile_id": execution_profile_id,
            "price_snapshot_id": price_snapshot_id,
            "recommendations": recommendations,
        }
        checksum = hashlib.sha256(
            json.dumps(authority, sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest()
        with self.database.session_factory.begin() as session:
            existing = session.scalar(
                select(TodayDecisionExecutionPlanORM).where(
                    TodayDecisionExecutionPlanORM.checksum == checksum
                )
            )
            if existing is not None:
                return existing.id
            row = TodayDecisionExecutionPlanORM(
                id=f"execution-plan-{checksum[:24]}",
                decision_id=decision_id,
                readiness_assessment_id=assessment_id,
                account_id=account_id,
                account_snapshot_id=account_snapshot_id,
                execution_profile_id=execution_profile_id,
                price_snapshot_id=price_snapshot_id,
                recommendations_json=recommendations,
                checksum=checksum,
                created_at=datetime.now(UTC),
            )
            session.add(row)
        return row.id

    def _account_for_portfolio(self, portfolio_id: str | None) -> dict[str, object] | None:
        if portfolio_id is None:
            return None
        return self.repository.account_for_portfolio(portfolio_id)

    def _completed_backtest_id(self, strategy_version_id: str | None) -> str | None:
        if strategy_version_id is None:
            return None
        with self.database.session_factory() as session:
            rows = session.execute(
                select(StrategyBacktestTrialORM, StrategyBacktestTrialCompletionORM)
                .join(
                    StrategyBacktestTrialCompletionORM,
                    StrategyBacktestTrialCompletionORM.trial_id == StrategyBacktestTrialORM.id,
                )
                .where(
                    StrategyBacktestTrialORM.strategy_version_id == strategy_version_id,
                    StrategyBacktestTrialCompletionORM.status == "completed",
                    StrategyBacktestTrialCompletionORM.reason_code.is_(None),
                )
                .order_by(StrategyBacktestTrialCompletionORM.completed_at.desc())
            ).all()
            for trial, completion in rows:
                if completion.strategy_content_checksum != trial.strategy_content_checksum:
                    continue
                backtest = session.scalar(
                    select(BacktestORM)
                    .join(
                        BacktestScenarioORM,
                        BacktestScenarioORM.backtest_id == BacktestORM.id,
                    )
                    .join(
                        BacktestScenarioPartitionORM,
                        BacktestScenarioPartitionORM.scenario_id == BacktestScenarioORM.id,
                    )
                    .where(
                        BacktestScenarioPartitionORM.trial_id == trial.id,
                        BacktestScenarioORM.protocol == "promotion",
                        BacktestORM.strategy_version_id == strategy_version_id,
                    )
                    .limit(1)
                )
                metrics = None if backtest is None else backtest.metrics_json
                gates = metrics.get("gates") if isinstance(metrics, dict) else None
                if _promotion_gates_passed(gates, completion.gates_checksum):
                    return trial.id
        return None

    def _formal_backtest_authority(
        self,
        strategy_version_id: str | None,
        snapshot_id: str | None,
    ) -> tuple[str | None, bool]:
        promoted_trial_id = self._completed_backtest_id(strategy_version_id)
        if promoted_trial_id is not None:
            return promoted_trial_id, True
        if strategy_version_id != "strategy-price-baseline-v2" or snapshot_id is None:
            return None, False
        with self.database.session_factory() as session:
            row = session.execute(
                select(BacktestORM.id, StrategyEvidenceORM.status)
                .join(
                    StrategyEvidenceORM,
                    StrategyEvidenceORM.backtest_id == BacktestORM.id,
                )
                .where(
                    BacktestORM.snapshot_id == snapshot_id,
                    BacktestORM.mode == "live",
                    BacktestORM.strategy == "price-baseline-v2",
                    StrategyEvidenceORM.mode == "live",
                    StrategyEvidenceORM.strategy == "price-baseline-v2",
                )
                .order_by(StrategyEvidenceORM.created_at.desc())
                .limit(1)
            ).first()
        if row is None:
            return None, False
        return str(row.id), row.status == "paper_ready"

    def _required_factor_groups(self, strategy_version_id: str | None) -> tuple[str, ...]:
        if strategy_version_id is None:
            return ("momentum", "quality", "risk", "value")
        with self.database.session_factory() as session:
            families = session.scalars(
                select(FactorVersionORM.family)
                .join(
                    StrategyVersionFactorORM,
                    StrategyVersionFactorORM.factor_version_id == FactorVersionORM.id,
                )
                .where(StrategyVersionFactorORM.strategy_version_id == strategy_version_id)
                .distinct()
                .order_by(FactorVersionORM.family)
            ).all()
        return tuple(families) or ("momentum", "quality", "risk", "value")

    @staticmethod
    def _available_factor_groups(
        result: dict[str, object], actions: list[dict[str, object]]
    ) -> tuple[str, ...]:
        del result
        if not actions:
            return ()
        required = {"momentum", "quality", "value", "risk"}
        available = set(required)
        for item in actions:
            details = item.get("factor_details")
            scores = details.get("group_scores") if isinstance(details, dict) else None
            if not isinstance(scores, dict):
                return ()
            available.intersection_update(
                group for group in required if scores.get(group) is not None
            )
        return tuple(sorted(available))

    @staticmethod
    def _target_weights_complete(actions: list[dict[str, object]]) -> bool:
        if not actions:
            return False
        total = Decimal("0")
        for item in actions:
            value = item.get("target_weight")
            if value is None:
                return False
            try:
                weight = Decimal(str(value))
            except (InvalidOperation, ValueError):
                return False
            if not weight.is_finite() or weight < 0 or weight > 1:
                return False
            total += weight
        return total <= Decimal("1.0000001")

    def _persist_readiness(self, decision_id: object, assessment) -> str | None:  # type: ignore[no-untyped-def]
        if not isinstance(decision_id, str):
            return None
        now = datetime.now(UTC)
        with self.database.session_factory.begin() as session:
            if session.get(TodayDecisionORM, decision_id) is None:
                return None
            row = session.scalar(
                select(DecisionReadinessAssessmentORM).where(
                    DecisionReadinessAssessmentORM.checksum == assessment.checksum
                )
            )
            if row is None:
                row = DecisionReadinessAssessmentORM(
                    id=f"readiness-{assessment.checksum[:24]}",
                    checksum=assessment.checksum,
                    policy_version=assessment.policy_version,
                    state=assessment.state.value,
                    capital_state=assessment.capital_state.value,
                    reason_codes_json=list(assessment.reason_codes),
                    missing_factor_groups_json=list(assessment.missing_factor_groups),
                    authority_json=assessment.authority,
                    created_at=now,
                )
                session.add(row)
                session.flush()
            link = session.scalar(
                select(TodayDecisionReadinessLinkORM).where(
                    TodayDecisionReadinessLinkORM.decision_id == decision_id,
                    TodayDecisionReadinessLinkORM.assessment_id == row.id,
                )
            )
            if link is None:
                link_checksum = hashlib.sha256(f"{decision_id}:{row.id}".encode()).hexdigest()
                session.add(
                    TodayDecisionReadinessLinkORM(
                        id=f"readiness-link-{link_checksum[:24]}",
                        decision_id=decision_id,
                        assessment_id=row.id,
                        created_at=now,
                    )
                )
            assessment_id = row.id
        return assessment_id
