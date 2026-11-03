from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator, Callable, Mapping
from contextlib import suppress
from dataclasses import replace
from datetime import UTC, datetime
from typing import Any

from us_stock_quant.application.alerts import RiskAlertService
from us_stock_quant.domain.calendar import TradingCalendar
from us_stock_quant.domain.market_data import (
    MarketSession,
    MonitoringPlan,
    NormalizedQuote,
    QuoteLatency,
    classify_quote_latency,
)
from us_stock_quant.infrastructure.provider_errors import ProviderError
from us_stock_quant.infrastructure.repositories import LatestQuoteRepository

RECONNECT_DELAYS = (1, 2, 4, 8, 16, 30)
FALLBACK_POLL_SECONDS = 15
ALPACA_STREAM_LIMIT = 30
FINNHUB_STREAM_LIMIT = 50

logger = logging.getLogger(__name__)


def quote_payload(quote: NormalizedQuote) -> dict[str, Any]:
    return {
        "ticker": quote.ticker,
        "price": quote.price,
        "bid": quote.bid,
        "ask": quote.ask,
        "last_size": quote.last_size,
        "market_timestamp": quote.market_timestamp.isoformat(),
        "received_at": quote.received_at.isoformat(),
        "provider": quote.provider,
        "feed": quote.feed,
        "latency_state": quote.latency_state.value,
        "market_session": quote.market_session.value,
    }


class QuoteHub:
    def __init__(
        self,
        primary: Any,
        fallback: Any | None,
        quote_repository: LatestQuoteRepository,
        alert_service: RiskAlertService,
        *,
        secondary: Any | None = None,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
        queue_size: int = 100,
    ) -> None:
        self.primary = primary
        self.secondary = secondary
        self.fallback = fallback
        self.quote_repository = quote_repository
        self.alert_service = alert_service
        self.clock = clock
        self.queue_size = queue_size
        self.plan = MonitoringPlan((), ())
        self._risk_context: dict[str, dict[str, float]] = {}
        self._subscribers: set[asyncio.Queue[dict[str, Any]]] = set()
        self._task: asyncio.Task[None] | None = None
        self._started = False
        self._loop: asyncio.AbstractEventLoop | None = None
        self._calendar = TradingCalendar()
        self._quote_write_lock = asyncio.Lock()

    def provider_assignments(self) -> dict[str, tuple[str, ...]]:
        ordered = tuple(dict.fromkeys((*self.plan.streaming, *self.plan.polling)))
        primary_count = min(ALPACA_STREAM_LIMIT, len(ordered)) if self.primary is not None else 0
        primary = ordered[:primary_count]
        if self.secondary is not None:
            secondary_count = min(FINNHUB_STREAM_LIMIT, len(ordered))
            secondary = ordered[:secondary_count]
            secondary_rest = ordered[secondary_count:]
            fallback = ()
        else:
            secondary = ()
            secondary_rest = ()
            fallback = ordered[primary_count:] if self.fallback is not None else ()
        return {
            "alpaca": primary,
            "finnhub": secondary,
            "finnhub-rest": secondary_rest,
            "twelve-data": fallback,
        }

    def set_monitoring_plan(self, plan: MonitoringPlan) -> None:
        normalized = MonitoringPlan(
            tuple(dict.fromkeys(item.upper().replace(".", "-") for item in plan.streaming)),
            tuple(dict.fromkeys(item.upper().replace(".", "-") for item in plan.polling)),
        )
        if normalized == self.plan:
            return
        self.plan = normalized
        if self._started:
            if self._task is not None:
                self._task.cancel()
                self._task.add_done_callback(self._consume_task_result)
            self._task = asyncio.create_task(self._supervise())

    @staticmethod
    def _consume_task_result(task: asyncio.Task[None]) -> None:
        with suppress(asyncio.CancelledError):
            task.exception()

    def set_risk_context(self, context: Mapping[str, Mapping[str, float]]) -> None:
        self._risk_context = {
            ticker.upper().replace(".", "-"): dict(values) for ticker, values in context.items()
        }

    def latest(self, tickers: list[str] | None = None) -> list[NormalizedQuote]:
        now = self.clock()
        return [
            replace(item, latency_state=classify_quote_latency(item, now))
            for item in self.quote_repository.list(tickers)
        ]

    async def start(self) -> None:
        if self._started:
            return
        self._started = True
        self._task = asyncio.create_task(self._supervise())

    async def stop(self) -> None:
        self._started = False
        task, self._task = self._task, None
        if task is not None:
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
            except Exception as error:
                logger.error(
                    "quote hub background task failed during shutdown: exception_type=%s",
                    type(error).__name__,
                )

    async def _broadcast(self, event: dict[str, Any]) -> None:
        for queue in tuple(self._subscribers):
            if event.get("type") == "quote" and queue.full():
                buffer = queue._queue  # type: ignore[attr-defined]
                for index, queued in enumerate(buffer):
                    if queued.get("type") == "quote":
                        del buffer[index]
                        break
                else:
                    continue
            if event.get("type") == "quote":
                queue.put_nowait(event)
            else:
                await queue.put(event)

    async def subscribe(self) -> AsyncIterator[dict[str, Any]]:
        self._loop = asyncio.get_running_loop()
        queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=self.queue_size)
        self._subscribers.add(queue)
        await queue.put(
            {
                "type": "snapshot",
                "quotes": [quote_payload(item) for item in self.latest()],
            }
        )
        try:
            while True:
                yield await queue.get()
        finally:
            self._subscribers.discard(queue)

    def publish_for_test(self, quote: NormalizedQuote) -> None:
        """Inject a quote through the normal persistence/broadcast path in API tests."""
        if self._loop is None or not self._loop.is_running():
            raise RuntimeError("QuoteHub has no active subscriber loop")
        try:
            running = asyncio.get_running_loop()
        except RuntimeError:
            running = None
        if running is self._loop:
            self._loop.create_task(self._accept(quote))
            return
        future = asyncio.run_coroutine_threadsafe(self._accept(quote), self._loop)
        future.result(timeout=5)

    async def _accept(self, quote: NormalizedQuote) -> None:
        async with self._quote_write_lock:
            await asyncio.to_thread(self.quote_repository.upsert, quote)
        await self._broadcast({"type": "quote", "quote": quote_payload(quote)})
        context = self._risk_context.get(quote.ticker)
        if context is None:
            return
        alerts = self.alert_service.evaluate(
            quote,
            previous_close=context["previous_close"],
            daily_volatility=context["daily_volatility"],
            target_weight=context["target_weight"],
            live_weight=context["live_weight"],
        )
        for alert in alerts:
            await self._broadcast(
                {
                    "type": "alert",
                    "alert": {
                        "id": alert.id,
                        "ticker": alert.ticker,
                        "kind": alert.kind,
                        "severity": alert.severity,
                        "message": alert.message,
                        "threshold": alert.threshold,
                        "quote": alert.quote,
                        "provider": alert.provider,
                        "market_timestamp": alert.market_timestamp.isoformat(),
                        "created_at": alert.created_at.isoformat(),
                    },
                }
            )

    async def _fallback_once(self, symbols: list[str]) -> None:
        if self.fallback is None or not symbols:
            return
        unique = list(dict.fromkeys(symbols))
        quotes = await asyncio.to_thread(self.fallback.latest_quotes, unique)
        for quote in quotes:
            await self._accept(quote)

    async def _secondary_rest_once(self, symbols: list[str]) -> None:
        latest_quotes = getattr(self.secondary, "latest_quotes", None)
        if not callable(latest_quotes) or not symbols:
            return
        unique = list(dict.fromkeys(symbols))
        for offset in range(0, len(unique), FINNHUB_STREAM_LIMIT):
            batch = unique[offset : offset + FINNHUB_STREAM_LIMIT]
            quotes = await asyncio.to_thread(latest_quotes, batch)
            for quote in quotes:
                await self._accept(quote)

    def _needs_fallback(self, quote: NormalizedQuote | None, now: datetime) -> bool:
        if quote is None:
            return True
        if (
            quote.market_session is MarketSession.CLOSED
            and quote.market_timestamp.date() >= self._calendar.latest_completed_session(now)
        ):
            return False
        return quote.latency_state is not QuoteLatency.REALTIME

    async def poll_fallback_once(self) -> None:
        monitored = list(dict.fromkeys((*self.plan.polling, *self.plan.streaming)))
        latest = {item.ticker: item for item in self.latest(monitored)}
        now = self.clock()
        await self._fallback_once(
            [ticker for ticker in monitored if self._needs_fallback(latest.get(ticker), now)]
        )

    async def poll_secondary_rest_once(self) -> None:
        # The websocket assignments describe the preferred realtime path, not
        # guaranteed coverage.  A quiet, disconnected, or provider-rejected
        # stream can otherwise leave the first 50 symbols permanently empty.
        # Re-check the complete monitoring universe and let the provider's
        # shared minute budget bound REST usage.
        symbols = list(dict.fromkeys((*self.plan.streaming, *self.plan.polling)))
        latest = {item.ticker: item for item in self.latest(symbols)}
        now = self.clock()
        await self._secondary_rest_once(
            [ticker for ticker in symbols if self._needs_fallback(latest.get(ticker), now)]
        )

    async def _poll_fallback(self) -> None:
        while True:
            try:
                await self.poll_fallback_once()
            except asyncio.CancelledError:
                raise
            except ProviderError as error:
                await self._broadcast(
                    {
                        "type": "provider_status",
                        "provider": "twelve-data",
                        "state": error.category,
                        "message": str(error),
                    }
                )
                if not error.retryable:
                    return
            await asyncio.sleep(FALLBACK_POLL_SECONDS)

    async def _poll_secondary_rest(self) -> None:
        while True:
            try:
                await self.poll_secondary_rest_once()
            except asyncio.CancelledError:
                raise
            except ProviderError as error:
                await self._broadcast(
                    {
                        "type": "provider_status",
                        "provider": "finnhub",
                        "state": error.category,
                        "message": str(error),
                    }
                )
                if not error.retryable:
                    return
            await asyncio.sleep(FALLBACK_POLL_SECONDS)

    async def _run_stream_once(self, provider: Any, symbols: tuple[str, ...]) -> None:
        if provider is None or not symbols:
            return
        async for quote in provider.stream(symbols):
            await self._accept(quote)

    async def run_cycle(self) -> None:
        assignments = self.provider_assignments()
        await asyncio.gather(
            self._run_stream_once(self.primary, assignments["alpaca"]),
            self._run_stream_once(self.secondary, assignments["finnhub"]),
        )
        await self.poll_secondary_rest_once()
        monitored = list(dict.fromkeys((*self.plan.streaming, *self.plan.polling)))
        latest = {item.ticker: item for item in self.latest(monitored)}
        now = self.clock()
        fallback_symbols = [
            ticker for ticker in monitored if self._needs_fallback(latest.get(ticker), now)
        ]
        await self._fallback_once(fallback_symbols)

    async def _supervise_stream(
        self,
        name: str,
        provider: Any,
        symbols: tuple[str, ...],
    ) -> None:
        attempt = 0
        while self._started:
            try:
                await self._broadcast(
                    {"type": "provider_status", "provider": name, "state": "connecting"}
                )
                await self._run_stream_once(provider, symbols)
                await self._broadcast(
                    {"type": "provider_status", "provider": name, "state": "disconnected"}
                )
                delay = RECONNECT_DELAYS[min(attempt, len(RECONNECT_DELAYS) - 1)]
                attempt += 1
            except asyncio.CancelledError:
                raise
            except ProviderError as error:
                await self._broadcast(
                    {
                        "type": "provider_status",
                        "provider": name,
                        "state": error.category,
                        "message": str(error),
                    }
                )
                if not error.retryable:
                    return
                delay = RECONNECT_DELAYS[min(attempt, len(RECONNECT_DELAYS) - 1)]
                attempt += 1
            await asyncio.sleep(delay)

    async def _supervise(self) -> None:
        assignments = self.provider_assignments()
        tasks: list[asyncio.Task[None]] = []
        if assignments["alpaca"]:
            tasks.append(
                asyncio.create_task(
                    self._supervise_stream("alpaca", self.primary, assignments["alpaca"])
                )
            )
        if assignments["finnhub"]:
            tasks.append(
                asyncio.create_task(
                    self._supervise_stream("finnhub", self.secondary, assignments["finnhub"])
                )
            )
        if assignments["finnhub-rest"] and callable(getattr(self.secondary, "latest_quotes", None)):
            tasks.append(asyncio.create_task(self._poll_secondary_rest()))
        if self.fallback is not None:
            tasks.append(asyncio.create_task(self._poll_fallback()))
        if not tasks:
            await asyncio.Future()
            return
        try:
            await asyncio.gather(*tasks)
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
