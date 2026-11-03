from __future__ import annotations

import json
import math
from dataclasses import dataclass
from datetime import date, datetime
from typing import TYPE_CHECKING, Any

import numpy as np
import pandas as pd

from us_stock_quant.domain.research_protocol import FactorRecipe, FactorSource
from us_stock_quant.infrastructure.database import Database
from us_stock_quant.infrastructure.orm import (
    DataSnapshotORM,
    QuantResearchRunORM,
    ResearchContextSnapshotORM,
)

if TYPE_CHECKING:
    from us_stock_quant.application.factor_research import FactorResearchService


SEC_FOUR_FACTOR_COLUMNS = frozenset(
    {"sec_quality", "sec_balance_quality", "sec_earnings_yield", "sec_fcf_yield"}
)

_OBSERVATION_POLICY = {"as_of": "session_close", "lag_sessions": 1, "missing": None}


def _recipe(
    name: str,
    family: str,
    column: str,
    sources: tuple[FactorSource, ...],
) -> FactorRecipe:
    return FactorRecipe.create(
        name=name,
        family=family,
        source_dependencies=sources,
        expression={"operator": "column", "name": column},
        observation_policy=_OBSERVATION_POLICY,
        expected_direction=1,
        primary_horizon=20,
        parent_factor_version_id=None,
    )


FOUR_FACTOR_RECIPES = (
    _recipe("sec-quality-v1", "quality", "sec_quality", (FactorSource.SEC,)),
    _recipe(
        "sec-balance-quality-v1",
        "quality",
        "sec_balance_quality",
        (FactorSource.SEC,),
    ),
    _recipe(
        "sec-earnings-yield-v1",
        "value",
        "sec_earnings_yield",
        (FactorSource.SEC, FactorSource.PRICE_VOLUME),
    ),
    _recipe(
        "sec-fcf-yield-v1",
        "value",
        "sec_fcf_yield",
        (FactorSource.SEC, FactorSource.PRICE_VOLUME),
    ),
)

_FACT_COLUMNS = (
    "ticker",
    "tag",
    "value",
    "unit",
    "period_start",
    "period_end",
    "fiscal_year",
    "fiscal_period",
    "form",
    "filing_date",
    "accepted_at",
    "available_at",
    "accession",
)
_FACT_COLUMNS_WITH_CIK = (
    "ticker",
    "cik",
    *_FACT_COLUMNS[1:],
)
_FLOW_TAGS = {
    "revenue": (
        "RevenueFromContractWithCustomerExcludingAssessedTax",
        "Revenues",
        "SalesRevenueNet",
    ),
    "net_income": ("NetIncomeLoss", "ProfitLoss"),
    "operating_cash": ("NetCashProvidedByUsedInOperatingActivities",),
    "capex": ("PaymentsToAcquirePropertyPlantAndEquipment",),
}
_INSTANT_TAGS = {
    "equity": (
        "StockholdersEquity",
        "StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest",
    ),
    "debt_current": (
        "LongTermDebtAndFinanceLeaseObligationsCurrent",
        "LongTermDebtAndCapitalLeaseObligationsCurrent",
        "LongTermDebtCurrent",
    ),
    "debt_noncurrent": (
        "LongTermDebtAndFinanceLeaseObligationsNoncurrent",
        "LongTermDebtAndCapitalLeaseObligations",
        "LongTermDebtNoncurrent",
    ),
    "shares": ("EntityCommonStockSharesOutstanding", "CommonStockSharesOutstanding"),
}
_FACTOR_REQUIREMENTS = {
    "sec_quality": (
        _FLOW_TAGS["revenue"],
        _FLOW_TAGS["net_income"],
        _FLOW_TAGS["operating_cash"],
        _FLOW_TAGS["capex"],
        _INSTANT_TAGS["equity"],
    ),
    "sec_balance_quality": (
        _INSTANT_TAGS["equity"],
        _INSTANT_TAGS["debt_current"],
        _INSTANT_TAGS["debt_noncurrent"],
    ),
    "sec_earnings_yield": (_FLOW_TAGS["net_income"], _INSTANT_TAGS["shares"]),
    "sec_fcf_yield": (
        _FLOW_TAGS["operating_cash"],
        _FLOW_TAGS["capex"],
        _INSTANT_TAGS["shares"],
    ),
}
_FORMAL_FINANCIAL_FORMS = frozenset({"10-K", "10-Q", "20-F", "40-F"})


@dataclass(frozen=True, slots=True)
class _ObservedValue:
    value: float
    available_at: datetime
    period_end: date
    accessions: tuple[str, ...]


class SecFourFactorCandidateService:
    """Expose fixed recipes only for a persisted LIVE point-in-time SEC context."""

    def __init__(
        self,
        database: Database,
        factor_research: FactorResearchService | None = None,
    ) -> None:
        self.database = database
        self.factor_research = factor_research

    def prepare(self, context_snapshot_id: str) -> tuple[FactorRecipe, ...]:
        if type(context_snapshot_id) is not str or not context_snapshot_id.strip():
            raise ValueError("research context id is required")
        with self.database.session_factory() as session:
            context = session.get(ResearchContextSnapshotORM, context_snapshot_id)
            if context is None:
                raise KeyError(context_snapshot_id)
            run = session.get(QuantResearchRunORM, context.run_id)
            if (
                run is None
                or run.mode != "live"
                or run.state != "running"
                or run.context_id != context.id
            ):
                raise ValueError("SEC candidates require one active bound LIVE research context")
            manifest = context.manifest_json
            if (
                not isinstance(manifest, dict)
                or manifest.get("mode") != "live"
                or manifest.get("run_id") != run.id
                or type(manifest.get("snapshot_id")) is not str
                or type(manifest.get("snapshot_checksum")) is not str
            ):
                raise ValueError("SEC candidate context authority is invalid")
            snapshot = session.get(DataSnapshotORM, manifest["snapshot_id"])
            if (
                snapshot is None
                or snapshot.mode != "live"
                or snapshot.state not in {"fresh", "partial"}
                or snapshot.checksum != manifest["snapshot_checksum"]
            ):
                raise ValueError("SEC candidate source snapshot authority is invalid")
            files = snapshot.manifest_json.get("files")
            if not isinstance(files, dict) or "sec_facts" not in files:
                raise ValueError("SEC facts are unavailable in the bound source snapshot")
        return FOUR_FACTOR_RECIPES

    def register(self, context_snapshot_id: str) -> tuple[FactorRecipe, ...]:
        recipes = self.prepare(context_snapshot_id)
        if self.factor_research is None:
            raise RuntimeError("factor research service is unavailable")
        with self.database.session_factory() as session:
            context = session.get(ResearchContextSnapshotORM, context_snapshot_id)
            assert context is not None
            run_id = context.run_id
        versions = self.factor_research.register_candidates(recipes, run_id)
        return tuple(version.recipe for version in versions)


def sec_factor_required_tags(
    facts: pd.DataFrame,
    columns: tuple[str, ...],
) -> tuple[str, ...]:
    if "tag" not in facts:
        raise ValueError("SEC factor coverage inputs are invalid")
    present = set(facts["tag"].astype(str))
    resolved = {
        next((tag for tag in aliases if tag in present), aliases[0])
        for aliases in sec_factor_requirement_tag_groups(columns)
    }
    return tuple(sorted(resolved))


def sec_factor_requirement_tag_groups(
    columns: tuple[str, ...],
) -> tuple[tuple[str, ...], ...]:
    if not columns or not set(columns) <= SEC_FOUR_FACTOR_COLUMNS:
        raise ValueError("SEC factor coverage inputs are invalid")
    return tuple(
        dict.fromkeys(aliases for column in columns for aliases in _FACTOR_REQUIREMENTS[column])
    )


def sec_factor_candidate_tags(
    facts: pd.DataFrame,
    columns: tuple[str, ...],
) -> tuple[str, ...]:
    """Return every present tag alias that can feed the fixed SEC candidates."""

    if not columns or not set(columns) <= SEC_FOUR_FACTOR_COLUMNS or "tag" not in facts:
        raise ValueError("SEC factor candidate inputs are invalid")
    present = set(facts["tag"].astype(str))
    return tuple(
        sorted(
            {
                tag
                for column in columns
                for aliases in _FACTOR_REQUIREMENTS[column]
                for tag in aliases
                if tag in present
            }
        )
    )


def _as_aware(value: object, field: str) -> datetime:
    if isinstance(value, pd.Timestamp):
        value = value.to_pydatetime()
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{field} must be an aware datetime")
    return value


def _as_optional_aware(value: object, field: str) -> datetime | None:
    if value is None or pd.isna(value):
        return None
    return _as_aware(value, field)


def _normalize_positive_cik(value: object, field: str) -> int:
    if isinstance(value, bool):
        raise ValueError(f"{field} must be a positive integer")
    if isinstance(value, (int, np.integer)):
        normalized = int(value)
    elif isinstance(value, (float, np.floating)):
        numeric = float(value)
        if not math.isfinite(numeric) or not numeric.is_integer():
            raise ValueError(f"{field} must be a positive integer")
        normalized = int(numeric)
    else:
        raise ValueError(f"{field} must be a positive integer")
    if normalized <= 0:
        raise ValueError(f"{field} must be a positive integer")
    return normalized


def _normalize_optional_feature_cik(value: object) -> int | None:
    if value is None or pd.isna(value):
        return None
    return _normalize_positive_cik(value, "SEC feature CIK identity")


def _validate_inputs(
    features: pd.DataFrame, facts: pd.DataFrame
) -> tuple[pd.DataFrame, pd.DataFrame]:
    required_features = {"session", "ticker", "decision_at", "close"}
    if not required_features <= set(features):
        raise ValueError("SEC factor feature schema is invalid")
    fact_columns = tuple(facts.columns)
    if fact_columns not in {_FACT_COLUMNS, _FACT_COLUMNS_WITH_CIK}:
        raise ValueError("SEC facts schema is invalid")
    feature_has_cik = "cik" in features
    fact_has_cik = "cik" in facts
    if feature_has_cik != fact_has_cik:
        raise ValueError("SEC feature and fact CIK identity must be provided together")
    result = features.copy(deep=True)
    source = facts.copy(deep=True)
    if result.duplicated(["session", "ticker"]).any():
        raise ValueError("duplicate SEC factor feature key")
    result["ticker"] = result["ticker"].astype(str).str.upper()
    source["ticker"] = source["ticker"].astype(str).str.upper()
    if feature_has_cik:
        result["cik"] = result["cik"].map(_normalize_optional_feature_cik).astype("Int64")
    if fact_has_cik:
        source["cik"] = source["cik"].map(
            lambda value: _normalize_positive_cik(value, "SEC fact CIK identity")
        )
    source["period_start"] = pd.to_datetime(source["period_start"], errors="raise").dt.date
    source["period_end"] = pd.to_datetime(source["period_end"], errors="raise").dt.date
    source["filing_date"] = pd.to_datetime(source["filing_date"], errors="raise").dt.date
    source["accepted_at"] = source["accepted_at"].map(
        lambda value: _as_optional_aware(value, "accepted_at")
    )
    source["available_at"] = source["available_at"].map(
        lambda value: _as_aware(value, "available_at")
    )
    result["decision_at"] = result["decision_at"].map(lambda value: _as_aware(value, "decision_at"))
    if source.duplicated(list(fact_columns)).any():
        source = source.drop_duplicates(list(fact_columns), keep="first")
    for value in source["value"]:
        if (
            isinstance(value, bool)
            or not isinstance(value, (int, float))
            or not math.isfinite(value)
        ):
            raise ValueError("SEC fact value must be finite")
    for value in result["close"]:
        if (
            isinstance(value, bool)
            or not isinstance(value, (int, float))
            or not math.isfinite(value)
        ):
            raise ValueError("raw close must be finite")
    if (result["close"] <= 0).any():
        raise ValueError("raw close must be positive")
    if (source["period_start"] > source["period_end"]).any():
        raise ValueError("SEC fact period is invalid")
    if source["accession"].astype(str).str.strip().eq("").any():
        raise ValueError("SEC accession must be non-blank")
    return result, source


def _preferred_tag(rows: pd.DataFrame, aliases: tuple[str, ...]) -> str | None:
    present = set(rows["tag"].astype(str))
    return next((tag for tag in aliases if tag in present), None)


def _one_terminal(rows: pd.DataFrame, *, identity: str) -> pd.Series:
    if rows.empty:
        raise LookupError(identity)
    latest = rows["available_at"].max()
    terminal = rows.loc[rows["available_at"].eq(latest)].drop_duplicates(list(_FACT_COLUMNS))
    latest_period_end = terminal["period_end"].max()
    terminal = terminal.loc[terminal["period_end"].eq(latest_period_end)]
    if len(terminal) != 1:
        if terminal["value"].nunique(dropna=False) != 1:
            raise ValueError(f"SEC {identity} selection is ambiguous")
        terminal = (
            terminal.assign(_is_amendment=terminal["form"].astype(str).str.endswith("/A"))
            .sort_values(
                ["_is_amendment", "period_start", "accession"],
                ascending=[False, False, False],
                na_position="last",
            )
            .head(1)
        )
    return terminal.iloc[0]


def _select_period_candidate(
    candidates: pd.DataFrame,
    *,
    fiscal_year: int,
    period: str,
) -> pd.Series | None:
    candidates = candidates.dropna(subset=["period_start", "period_end"])
    if candidates.empty:
        return None
    base_form = candidates["form"].astype(str).str.removesuffix("/A")
    durations = candidates.apply(
        lambda row: (row["period_end"] - row["period_start"]).days + 1,
        axis=1,
    )
    if period == "FY":
        # SEC companyfacts can label interim 10-Q contexts with ``fp=FY``.
        # They are not annual observations and can contain both YTD and
        # discrete-quarter values for the same accession.  Only an annual
        # filing with an annual-duration context is eligible for Q4 derivation.
        preferred = candidates.loc[base_form.isin({"10-K", "20-F", "40-F"}) & durations.ge(300)]
    else:
        quarterly = candidates.loc[base_form.eq("10-Q")]
        if quarterly.empty:
            return None
        quarterly_durations = durations.loc[quarterly.index]
        discrete = quarterly.loc[quarterly_durations.le(120)]
        preferred = discrete if not discrete.empty else quarterly
    if preferred.empty:
        return None
    return _one_terminal(preferred, identity=f"{fiscal_year} {period}")


def _period_candidate(rows: pd.DataFrame, fiscal_year: int, period: str) -> pd.Series | None:
    candidates = rows.loc[
        rows["fiscal_year"].eq(fiscal_year) & rows["fiscal_period"].astype(str).eq(period)
    ]
    return _select_period_candidate(
        candidates,
        fiscal_year=fiscal_year,
        period=period,
    )


def _period_alias_candidate(
    rows: pd.DataFrame,
    aliases: tuple[str, ...],
    fiscal_year: int,
    period: str,
) -> pd.Series | None:
    candidates = rows.loc[
        rows["fiscal_year"].eq(fiscal_year) & rows["fiscal_period"].astype(str).eq(period)
    ]
    for tag in aliases:
        selected = _select_period_candidate(
            candidates.loc[candidates["tag"].eq(tag)],
            fiscal_year=fiscal_year,
            period=period,
        )
        if selected is not None:
            return selected
    return None


def _flow_value(
    visible: pd.DataFrame,
    aliases: tuple[str, ...],
) -> _ObservedValue | None:
    alias_rows = visible.loc[visible["tag"].isin(aliases)].copy()
    if alias_rows.empty:
        return None
    rows = alias_rows.loc[alias_rows["unit"].astype(str).eq("USD")]
    if rows.empty:
        tag = _preferred_tag(alias_rows, aliases)
        assert tag is not None
        raise ValueError(f"SEC {tag} unit must be USD")

    def year_quarters(fiscal_year: int) -> dict[int, _ObservedValue]:
        year_values: dict[int, _ObservedValue] = {}
        selected = {
            period: _period_alias_candidate(rows, aliases, fiscal_year, period)
            for period in ("Q1", "Q2", "Q3", "FY")
        }
        annual = selected["FY"]
        cumulative: dict[str, pd.Series] = {}
        for period, item in selected.items():
            if item is not None:
                cumulative[period] = item
        previous: pd.Series | None = None
        for number, period in enumerate(("Q1", "Q2", "Q3"), start=1):
            item = cumulative.get(period)
            if item is None:
                previous = None
                continue
            duration = (item["period_end"] - item["period_start"]).days + 1
            if duration <= 120:
                value = float(item["value"])
                evidence = (str(item["accession"]),)
            elif previous is not None and item["period_start"] == previous["period_start"]:
                value = float(item["value"]) - float(previous["value"])
                evidence = (str(previous["accession"]), str(item["accession"]))
            else:
                previous = item
                continue
            year_values[fiscal_year * 4 + number - 1] = _ObservedValue(
                value=value,
                available_at=max(
                    item["available_at"],
                    previous["available_at"] if previous is not None else item["available_at"],
                ),
                period_end=item["period_end"],
                accessions=tuple(sorted(set(evidence))),
            )
            previous = item
        quarter_keys = tuple(fiscal_year * 4 + offset for offset in range(3))
        if annual is not None and all(key in year_values for key in quarter_keys):
            first_three = tuple(year_values[key] for key in quarter_keys)
            year_values[fiscal_year * 4 + 3] = _ObservedValue(
                value=float(annual["value"]) - sum(item.value for item in first_three),
                available_at=max(
                    annual["available_at"],
                    *(item.available_at for item in first_three),
                ),
                period_end=annual["period_end"],
                accessions=tuple(
                    sorted(
                        {
                            str(annual["accession"]),
                            *(accession for item in first_three for accession in item.accessions),
                        }
                    )
                ),
            )
        return year_values

    # The latest TTM can only contain quarters from the most recent fiscal year
    # with an observable quarter and its immediately preceding fiscal year.
    # Resolving every historical year on every disclosure is both unnecessary
    # and quadratic in a long-lived issuer's filing history.
    quarter_values: dict[int, _ObservedValue] = {}
    available_years = {int(fiscal_year) for fiscal_year in rows["fiscal_year"]}
    latest_year: int | None = None
    for fiscal_year in sorted(available_years, reverse=True):
        latest_values = year_quarters(fiscal_year)
        if latest_values:
            quarter_values.update(latest_values)
            latest_year = fiscal_year
            break
    if latest_year is not None and latest_year - 1 in available_years:
        quarter_values.update(year_quarters(latest_year - 1))
    if len(quarter_values) < 4:
        return None
    last = max(quarter_values)
    keys = tuple(range(last - 3, last + 1))
    if any(key not in quarter_values for key in keys):
        return None
    quarters = tuple(quarter_values[key] for key in keys)
    return _ObservedValue(
        value=sum(item.value for item in quarters),
        available_at=max(item.available_at for item in quarters),
        period_end=max(item.period_end for item in quarters),
        accessions=tuple(sorted({value for item in quarters for value in item.accessions})),
    )


def _instant_value(
    visible: pd.DataFrame,
    aliases: tuple[str, ...],
    *,
    unit: str,
) -> _ObservedValue | None:
    rows = visible.loc[visible["tag"].isin(aliases)].copy()
    if rows.empty:
        return None
    base_form = rows["form"].astype(str).str.strip().str.upper().str.removesuffix("/A")
    rows = rows.loc[base_form.isin(_FORMAL_FINANCIAL_FORMS)]
    if rows.empty:
        return None
    unit_rows = rows.loc[rows["unit"].astype(str).eq(unit)]
    if unit_rows.empty:
        tag = _preferred_tag(rows, aliases)
        assert tag is not None
        raise ValueError(f"SEC {tag} unit must be {unit}")
    latest_period = unit_rows["period_end"].max()
    latest_rows = unit_rows.loc[unit_rows["period_end"].eq(latest_period)]
    tag = _preferred_tag(latest_rows, aliases)
    assert tag is not None
    item = _one_terminal(latest_rows.loc[latest_rows["tag"].eq(tag)], identity=tag)
    return _ObservedValue(
        value=float(item["value"]),
        available_at=item["available_at"],
        period_end=item["period_end"],
        accessions=(str(item["accession"]),),
    )


def _divide(numerator: float | None, denominator: float | None) -> float | None:
    if numerator is None or denominator is None or denominator <= 0:
        return None
    return numerator / denominator


def _evidence(*values: _ObservedValue | None) -> tuple[datetime | None, date | None, str]:
    present = tuple(value for value in values if value is not None)
    if not present:
        return None, None, "[]"
    return (
        max(value.available_at for value in present),
        max(value.period_end for value in present),
        json.dumps(
            sorted({accession for value in present for accession in value.accessions}),
            separators=(",", ":"),
        ),
    )


def _point_in_time_identity_groups(
    result: pd.DataFrame,
    source: pd.DataFrame,
) -> tuple[dict[tuple[str, int | None], pd.DataFrame], Any]:
    use_cik = "cik" in result
    group_columns: str | list[str] = ["ticker", "cik"] if use_cik else "ticker"

    def identity_key(raw: object) -> tuple[str, int | None]:
        if use_cik:
            ticker, cik = raw  # type: ignore[misc]
            return str(ticker), None if pd.isna(cik) else int(cik)
        return str(raw), None

    facts_by_identity = {
        identity_key(identity): frame.sort_values("available_at", kind="stable").reset_index(
            drop=True
        )
        for identity, frame in source.groupby(group_columns, sort=False, dropna=False)
    }
    decision_columns = ["session", "ticker", "decision_at", "close"]
    sort_columns = ["ticker", "decision_at", "session"]
    if use_cik:
        decision_columns.insert(2, "cik")
        sort_columns.insert(1, "cik")
    decisions = result[decision_columns].sort_values(sort_columns, kind="stable")
    return facts_by_identity, decisions.groupby(group_columns, sort=False, dropna=False)


def _ambiguous_issuer_valuation_keys(result: pd.DataFrame) -> set[tuple[object, int]]:
    if "cik" not in result:
        return set()
    identities = result.loc[result["cik"].notna(), ["session", "ticker", "cik"]].copy()
    if identities.empty:
        return set()
    identities["security_count"] = identities.groupby(
        ["session", "cik"],
        sort=False,
    )["ticker"].transform("nunique")
    ambiguous = identities.loc[identities["security_count"].gt(1)]
    return {
        (row.session, int(row.cik))
        for row in ambiguous[["session", "cik"]].drop_duplicates().itertuples(index=False)
    }


def _is_ambiguous_issuer_valuation(
    decision: Any,
    *,
    use_cik: bool,
    ambiguous_keys: set[tuple[object, int]],
) -> bool:
    cik = getattr(decision, "cik", None)
    return use_cik and not pd.isna(cik) and (decision.session, int(cik)) in ambiguous_keys


def materialize_sec_four_factors(
    features: pd.DataFrame,
    facts: pd.DataFrame,
    columns: tuple[str, ...],
) -> pd.DataFrame:
    # Imported lazily because the Judge imports the point-in-time panel boundary.
    from us_stock_quant.domain.factors import QUALITY_WEIGHTS

    if (
        not columns
        or len(columns) != len(set(columns))
        or not set(columns) <= SEC_FOUR_FACTOR_COLUMNS
    ):
        raise ValueError("SEC four-factor columns are invalid")
    result, source = _validate_inputs(features, facts)
    required_tags = {
        tag for column in columns for aliases in _FACTOR_REQUIREMENTS[column] for tag in aliases
    }
    # A companyfacts snapshot contains thousands of unrelated concepts.  Only
    # relevant disclosures may advance the factor state; otherwise every new
    # footnote fact forces an identical full recomputation for every session.
    source = source.loc[source["tag"].isin(required_tags)].copy()
    rows: list[dict[str, Any]] = []
    facts_by_identity, decision_groups = _point_in_time_identity_groups(result, source)
    use_cik = "cik" in result
    ambiguous_valuation_keys = _ambiguous_issuer_valuation_keys(result)
    for raw_identity, ticker_decisions in decision_groups:
        identity = (
            (
                str(raw_identity[0]),
                None if pd.isna(raw_identity[1]) else int(raw_identity[1]),
            )
            if use_cik
            else (str(raw_identity), None)
        )
        ticker_source = facts_by_identity.get(identity, source.iloc[:0])
        cursor = 0
        previous_cursor = 0
        observed_values: list[_ObservedValue | None] | None = None
        component_specs = (
            ("flow", _FLOW_TAGS["revenue"], None),
            ("flow", _FLOW_TAGS["net_income"], None),
            ("flow", _FLOW_TAGS["operating_cash"], None),
            ("flow", _FLOW_TAGS["capex"], None),
            ("instant", _INSTANT_TAGS["equity"], "USD"),
            ("instant", _INSTANT_TAGS["debt_current"], "USD"),
            ("instant", _INSTANT_TAGS["debt_noncurrent"], "USD"),
            ("instant", _INSTANT_TAGS["shares"], "shares"),
        )
        for decision in ticker_decisions.itertuples(index=False):
            while (
                cursor < len(ticker_source)
                and ticker_source.iloc[cursor]["available_at"] <= decision.decision_at
            ):
                cursor += 1
            if observed_values is None or cursor != previous_cursor:
                visible = ticker_source.iloc[:cursor]
                changed_tags = set(ticker_source.iloc[previous_cursor:cursor]["tag"].astype(str))
                if observed_values is None:
                    observed_values = [None] * len(component_specs)
                for index, (kind, aliases, unit) in enumerate(component_specs):
                    if previous_cursor != 0 and not changed_tags.intersection(aliases):
                        continue
                    observed_values[index] = (
                        _flow_value(visible, aliases)
                        if kind == "flow"
                        else _instant_value(visible, aliases, unit=str(unit))
                    )
                previous_cursor = cursor
            assert observed_values is not None
            (
                revenue,
                net_income,
                operating_cash,
                capex,
                equity,
                debt_current,
                debt_noncurrent,
                shares,
            ) = observed_values
            free_cash = (
                None
                if operating_cash is None or capex is None
                else operating_cash.value - capex.value
            )
            roe = _divide(
                None if net_income is None else net_income.value,
                None if equity is None else equity.value,
            )
            net_margin = _divide(
                None if net_income is None else net_income.value,
                None if revenue is None else revenue.value,
            )
            fcf_margin = _divide(free_cash, None if revenue is None else revenue.value)
            quality = (
                None
                if roe is None or net_margin is None or fcf_margin is None
                else (
                    roe * QUALITY_WEIGHTS["roe"]
                    + net_margin * QUALITY_WEIGHTS["net_margin"]
                    + fcf_margin * QUALITY_WEIGHTS["fcf_margin"]
                )
                / (
                    QUALITY_WEIGHTS["roe"]
                    + QUALITY_WEIGHTS["net_margin"]
                    + QUALITY_WEIGHTS["fcf_margin"]
                )
            )
            debt = (
                None
                if debt_current is None or debt_noncurrent is None
                else debt_current.value + debt_noncurrent.value
            )
            balance = _divide(debt, None if equity is None else equity.value)
            ambiguous_valuation = _is_ambiguous_issuer_valuation(
                decision,
                use_cik=use_cik,
                ambiguous_keys=ambiguous_valuation_keys,
            )
            market_cap = (
                None
                if shares is None or ambiguous_valuation
                else shares.value * float(decision.close)
            )
            earnings_yield = _divide(
                None if net_income is None else net_income.value,
                market_cap,
            )
            fcf_yield = _divide(free_cash, market_cap)
            earnings_yield_evidence = (None, None) if ambiguous_valuation else (net_income, shares)
            fcf_yield_evidence = (
                (None, None, None) if ambiguous_valuation else (operating_cash, capex, shares)
            )
            values: dict[str, tuple[float | None, tuple[_ObservedValue | None, ...]]] = {
                "sec_quality": (quality, (net_income, revenue, operating_cash, capex, equity)),
                "sec_balance_quality": (
                    None if balance is None else -balance,
                    (debt_current, debt_noncurrent, equity),
                ),
                "sec_earnings_yield": (earnings_yield, earnings_yield_evidence),
                "sec_fcf_yield": (fcf_yield, fcf_yield_evidence),
            }
            item: dict[str, Any] = {"session": decision.session, "ticker": decision.ticker}
            for column in columns:
                value, evidence_values = values[column]
                available_at, period_end, evidence = _evidence(*evidence_values)
                item.update(
                    {
                        column: np.nan if value is None else value,
                        f"{column}_available_at": available_at,
                        f"{column}_filed_at": available_at,
                        f"{column}_period_end": period_end,
                        f"{column}_observed_at": period_end,
                        f"{column}_unit": (
                            None
                            if ambiguous_valuation
                            and column in {"sec_earnings_yield", "sec_fcf_yield"}
                            else "ratio"
                        ),
                        f"{column}_accession": evidence,
                        f"{column}_evidence": evidence,
                    }
                )
            rows.append(item)
    return result.merge(
        pd.DataFrame(rows),
        on=["session", "ticker"],
        how="left",
        validate="one_to_one",
    )


def materialize_sec_market_cap(
    features: pd.DataFrame,
    facts: pd.DataFrame,
) -> pd.DataFrame:
    result, source = _validate_inputs(features, facts)
    aliases = _INSTANT_TAGS["shares"]
    source = source.loc[source["tag"].isin(aliases)].copy()
    facts_by_identity, decision_groups = _point_in_time_identity_groups(result, source)
    use_cik = "cik" in result
    ambiguous_valuation_keys = _ambiguous_issuer_valuation_keys(result)
    rows: list[dict[str, Any]] = []
    for raw_identity, ticker_decisions in decision_groups:
        identity = (
            (
                str(raw_identity[0]),
                None if pd.isna(raw_identity[1]) else int(raw_identity[1]),
            )
            if use_cik
            else (str(raw_identity), None)
        )
        ticker_source = facts_by_identity.get(identity, source.iloc[:0])
        cursor = 0
        previous_cursor = -1
        shares: _ObservedValue | None = None
        for decision in ticker_decisions.itertuples(index=False):
            while (
                cursor < len(ticker_source)
                and ticker_source.iloc[cursor]["available_at"] <= decision.decision_at
            ):
                cursor += 1
            if cursor != previous_cursor:
                shares = _instant_value(ticker_source.iloc[:cursor], aliases, unit="shares")
                previous_cursor = cursor
            ambiguous_valuation = _is_ambiguous_issuer_valuation(
                decision,
                use_cik=use_cik,
                ambiguous_keys=ambiguous_valuation_keys,
            )
            # Zero/negative reported shares cannot establish a market value.
            # Keep the raw fact for audit, but do not turn it into a valid
            # zero-cap exposure or reuse an older positive filing.
            valuation_shares = (
                shares
                if not ambiguous_valuation and shares is not None and shares.value > 0
                else None
            )
            market_cap = (
                None if valuation_shares is None else valuation_shares.value * float(decision.close)
            )
            rows.append(
                {
                    "session": decision.session,
                    "ticker": decision.ticker,
                    "market_cap": np.nan if market_cap is None else market_cap,
                    "market_cap_available_at": (
                        None if valuation_shares is None else valuation_shares.available_at
                    ),
                    "market_cap_period_end": (
                        None if valuation_shares is None else valuation_shares.period_end
                    ),
                    "market_cap_accession": (
                        "[]"
                        if valuation_shares is None
                        else json.dumps(list(valuation_shares.accessions), separators=(",", ":"))
                    ),
                }
            )
    return result.merge(
        pd.DataFrame(rows),
        on=["session", "ticker"],
        how="left",
        validate="one_to_one",
    )


__all__ = [
    "FOUR_FACTOR_RECIPES",
    "SEC_FOUR_FACTOR_COLUMNS",
    "SecFourFactorCandidateService",
    "materialize_sec_four_factors",
    "materialize_sec_market_cap",
    "sec_factor_candidate_tags",
    "sec_factor_requirement_tag_groups",
    "sec_factor_required_tags",
]
