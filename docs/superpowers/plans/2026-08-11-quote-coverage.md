# Free Quote Coverage Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Cover the complete live screening universe with Alpaca, Finnhub, Twelve Data, Massive EOD, and the immutable LIVE snapshot without ever fabricating a price or showing an empty price when a valid completed-session reference exists.

**Architecture:** Keep vendor payloads inside two new infrastructure adapters. `QuoteHub` independently supervises Alpaca and Finnhub streams, uses Twelve Data only for missing or non-realtime symbols, and preserves the latest traceable quote. Massive becomes the preferred completed-session cross-check, with Twelve Data retained as the configured fallback validator.

**Tech Stack:** Python 3.12, FastAPI, Pydantic Settings, SQLAlchemy 2, httpx, websockets, exchange_calendars, pytest, React 19, TypeScript, Vitest, Playwright, SQLite.

## Global Constraints

- Work only inside `us-stock-quant`; do not stage the sibling A-share tree.
- A valid LIVE screening row must always contain a positive `reference_price` from its immutable daily snapshot.
- Realtime quotes may change display, P&L, drift, and observation alerts only; they must not change factors, ranking, targets, backtests, experiments, or signals.
- Alpaca receives at most 30 unique symbols; Finnhub receives at most 50 unique symbols.
- Twelve Data remains capped at 8 symbol credits per minute and 800 per UTC day.
- Massive is EOD-only in the free plan and must never be presented as realtime.
- A slower or older provider response must not overwrite a newer cached market timestamp.
- API keys remain backend-only `SecretStr` values and must not survive in URLs, exceptions, API responses, SQLite, frontend assets, or Git.
- All provider failures use fixed categories: `authentication`, `rate_limited`, `network`, `schema_changed`, `license`, or `unavailable`.
- Execute every production behavior with RED-GREEN-REFACTOR TDD.

---

### Task 1: Secret-safe configuration and quote ordering

**Files:**
- Modify: `.env.example`
- Modify: `backend/src/us_stock_quant/infrastructure/settings.py`
- Modify: `backend/src/us_stock_quant/infrastructure/repositories.py`
- Modify: `backend/tests/infrastructure/test_settings.py`
- Modify: `backend/tests/infrastructure/test_quote_repositories.py`

**Interfaces:**
- Produces: `ProviderSettings.massive_api_key: SecretStr | None`.
- Produces: `configuration_status()` keys `finnhub_quotes` and `massive` in addition to existing keys.
- Produces: deterministic same-timestamp quote precedence `alpaca > finnhub > twelve-data > massive`.

- [ ] **Step 1: Write failing settings and ordering tests**

```python
def test_quote_provider_settings_are_boolean_and_secret_safe(tmp_path: Path) -> None:
    settings = ProviderSettings(
        finnhub_api_key=SecretStr("test-finnhub"),
        massive_api_key=SecretStr("test-massive"),
    )
    assert settings.configuration_status()["finnhub_quotes"] is True
    assert settings.configuration_status()["massive"] is True
    assert "test-finnhub" not in repr(settings)
    assert "test-massive" not in repr(settings)


def test_equal_market_time_keeps_higher_priority_provider(tmp_path: Path) -> None:
    repository = LatestQuoteRepository(make_database(tmp_path))
    repository.upsert(quote_from("finnhub", 201, MARKET_TIME))
    repository.upsert(quote_from("twelve-data", 199, MARKET_TIME))
    assert repository.get("AAPL").price == 201
```

- [ ] **Step 2: Run tests and verify RED**

Run: `backend/.venv/bin/pytest backend/tests/infrastructure/test_settings.py backend/tests/infrastructure/test_quote_repositories.py -q`

Expected: failures for the absent Massive setting/status and equal-timestamp precedence.

- [ ] **Step 3: Implement minimal settings and SQL precedence**

```python
massive_api_key: SecretStr | None = None

QUOTE_PROVIDER_PRIORITY = {
    "massive": 1,
    "twelve-data": 2,
    "finnhub": 3,
    "alpaca": 4,
}
```

Add `massive_api_key` to the existing blank-value validator. In `LatestQuoteRepository.upsert()`, permit an equal timestamp update only when the incoming provider priority is strictly greater than the stored provider priority; never interpolate provider input into SQL.

- [ ] **Step 4: Run tests and verify GREEN**

Run: `backend/.venv/bin/pytest backend/tests/infrastructure/test_settings.py backend/tests/infrastructure/test_quote_repositories.py -q`

Expected: all selected tests pass.

### Task 2: Finnhub realtime adapter

**Files:**
- Create: `backend/src/us_stock_quant/infrastructure/finnhub_quote_provider.py`
- Create: `backend/tests/infrastructure/test_finnhub_quote_provider.py`

**Interfaces:**
- Produces: `FinnhubQuoteProvider(api_key: SecretStr, *, transport: httpx.BaseTransport | None = None, socket_factory: Callable[[str], Any] = websockets.connect, clock: Callable[[], datetime] = lambda: datetime.now(UTC))`.
- Produces: `latest_quotes(tickers: list[str]) -> list[NormalizedQuote]`.
- Produces: `stream(tickers: tuple[str, ...]) -> AsyncIterator[NormalizedQuote]`.
- Maximum: `SYMBOL_LIMIT = 50`.

- [ ] **Step 1: Write failing REST tests**

```python
def test_finnhub_rest_uses_header_and_maps_quote() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers["x-finnhub-token"] == "test-key"
        assert "test-key" not in str(request.url)
        return httpx.Response(
            200,
            json={"c": 220.5, "pc": 219.0, "t": 1786113000},
            request=request,
        )
    provider = FinnhubQuoteProvider(
        SecretStr("test-key"), transport=httpx.MockTransport(handler), clock=lambda: NOW
    )
    quote = provider.latest_quotes(["AAPL"])[0]
    assert (quote.ticker, quote.provider, quote.feed) == ("AAPL", "finnhub", "rest-quote")
```

Cover 401/403, 429, timeout, non-object payload, non-positive price, missing timestamp, a symbol mismatch, and error rendering that cannot contain the key.

- [ ] **Step 2: Run REST tests and verify RED**

Run: `backend/.venv/bin/pytest backend/tests/infrastructure/test_finnhub_quote_provider.py -q`

Expected: collection fails because the adapter does not exist.

- [ ] **Step 3: Implement strict REST mapping**

```python
class FinnhubQuoteProvider:
    REST_URL = "https://finnhub.io/api/v1/quote"
    WS_BASE_URL = "wss://ws.finnhub.io"
    SYMBOL_LIMIT = 50

    def latest_quotes(self, tickers: list[str]) -> list[NormalizedQuote]:
        normalized = tuple(dict.fromkeys(normalize_symbol(item) for item in tickers))
        if len(normalized) > self.SYMBOL_LIMIT:
            raise ValueError("Finnhub streaming is limited to 50 unique symbols")
        return [quote for ticker in normalized if (quote := self._rest_quote(ticker))]

    async def stream(self, tickers: tuple[str, ...]) -> AsyncIterator[NormalizedQuote]:
        normalized = tuple(dict.fromkeys(normalize_symbol(item) for item in tickers))
        if len(normalized) > self.SYMBOL_LIMIT:
            raise ValueError("Finnhub streaming is limited to 50 unique symbols")
        for quote in await asyncio.to_thread(self.latest_quotes, list(normalized)):
            yield quote
        async for quote in self._websocket_quotes(normalized):
            yield quote
```

Send the REST key only in `X-Finnhub-Token`. Normalize dots to hyphens, make one initial request per unique assigned symbol, map Unix seconds to UTC, derive the US market session, and classify latency using the shared domain function.

- [ ] **Step 4: Write failing WebSocket tests**

```python
@pytest.mark.asyncio
async def test_finnhub_stream_bootstraps_then_subscribes_and_maps_trade() -> None:
    quote = await anext(provider.stream(("AAPL", "MSFT")))
    assert socket.sent == [
        {"type": "subscribe", "symbol": "AAPL"},
        {"type": "subscribe", "symbol": "MSFT"},
    ]
    assert quote.provider == "finnhub"
    assert quote.feed == "websocket-trade"
```

Also test the 50/51 boundary before connection, ping frames, provider error frames, malformed JSON, hostile symbols, cancellation, safe close failure handling, and network exceptions that do not retain the credential-bearing URL.

- [ ] **Step 5: Implement and verify WebSocket GREEN**

Run: `backend/.venv/bin/pytest backend/tests/infrastructure/test_finnhub_quote_provider.py -q`

Expected: all Finnhub tests pass without warnings or secret output.

### Task 3: Massive completed-session adapter and validator fallback

**Files:**
- Create: `backend/src/us_stock_quant/infrastructure/massive_eod_provider.py`
- Create: `backend/src/us_stock_quant/application/close_validation.py`
- Create: `backend/tests/infrastructure/test_massive_eod_provider.py`
- Create: `backend/tests/application/test_close_validation.py`
- Modify: `backend/src/us_stock_quant/application/data_coordinator.py`
- Modify: `backend/tests/application/test_data_coordinator.py`

**Interfaces:**
- Produces: `MassiveEodProvider(api_key: SecretStr, *, transport: httpx.BaseTransport | None = None, clock: Callable[[], datetime] = lambda: datetime.now(UTC))`.
- Produces: `latest_closes(tickers: list[str]) -> dict[str, float]`.
- Produces: `CloseValidatorCascade(providers: tuple[tuple[str, QuoteFallbackProvider], ...])` with `latest_closes()` and `last_provider`.

- [ ] **Step 1: Write failing grouped-daily tests**

```python
def test_massive_fetches_latest_completed_session_once_for_all_symbols() -> None:
    closes = provider.latest_closes(["AAPL", "MSFT"])
    assert closes == {"AAPL": 220.0, "MSFT": 450.0}
    assert requests == ["/v2/aggs/grouped/locale/us/market/stocks/2026-08-07"]
```

Assert Bearer/header authentication, `adjusted=true`, exact requested-date matching, unique requested symbols, positive finite closes, omission of unrelated market rows, and fixed safe mappings for 401/403/429/5xx/network/schema failures.

- [ ] **Step 2: Run tests and verify RED**

Run: `backend/.venv/bin/pytest backend/tests/infrastructure/test_massive_eod_provider.py backend/tests/application/test_close_validation.py -q`

Expected: collection fails because both modules are absent.

- [ ] **Step 3: Implement adapter and cascade**

```python
class CloseValidatorCascade:
    def latest_closes(self, tickers: list[str]) -> dict[str, float]:
        remaining = list(tickers)
        closes = {}
        for name, provider in self.providers:
            try:
                values = provider.latest_closes(remaining)
            except ProviderError:
                continue
            if values:
                closes.update(values)
                remaining = [ticker for ticker in remaining if ticker not in values]
            if not remaining:
                break
        return closes
```

The production implementation must retain safe per-provider failure categories for health reporting without persisting raw exceptions. Massive is first when configured; Twelve Data receives only the still-missing symbols. `DailySnapshotCoordinator` records every successful validator name and uses `unavailable` only when neither returns any close.

- [ ] **Step 4: Verify GREEN and coordinator regression**

Run: `backend/.venv/bin/pytest backend/tests/infrastructure/test_massive_eod_provider.py backend/tests/application/test_close_validation.py backend/tests/application/test_data_coordinator.py -q`

Expected: all selected tests pass; prior Twelve-only behavior remains compatible.

### Task 4: Full-universe dual-stream QuoteHub

**Files:**
- Modify: `backend/src/us_stock_quant/application/monitoring.py`
- Modify: `backend/src/us_stock_quant/application/quote_hub.py`
- Modify: `backend/tests/application/test_monitoring.py`
- Modify: `backend/tests/application/test_quote_hub.py`

**Interfaces:**
- `QuoteHub(primary: Any | None, fallback: Any | None, quote_repository: LatestQuoteRepository, alert_service: RiskAlertService, *, secondary: Any | None = None, clock: Callable[[], datetime] = lambda: datetime.now(UTC), queue_size: int = 100)`.
- Produces: `provider_assignments() -> dict[str, tuple[str, ...]]`.
- Preserves: `latest()`, `start()`, `stop()`, `subscribe()`, `run_cycle()`, and `poll_fallback_once()`.

- [ ] **Step 1: Write failing full-universe allocation tests**

```python
def test_monitoring_includes_holdings_then_all_sixty_screening_rows() -> None:
    plan = service.current_plan()
    assert len(plan.streaming + plan.polling) == 60
    assert plan.streaming[:2] == ("AAPL", "MSFT")


def test_quote_hub_assigns_sixty_without_overlap() -> None:
    assignments = hub.provider_assignments()
    assert len(assignments["alpaca"]) == 30
    assert len(assignments["finnhub"]) == 30
    assert set(assignments["alpaca"]).isdisjoint(assignments["finnhub"])
```

Add only-Finnhub (50 + fallback remainder), only-Alpaca (30 + fallback remainder), no-stream-provider, and deterministic replan tests.

- [ ] **Step 2: Run allocation tests and verify RED**

Run: `backend/.venv/bin/pytest backend/tests/application/test_monitoring.py backend/tests/application/test_quote_hub.py -q`

Expected: failures because monitoring stops at Top 20 and QuoteHub has no secondary assignments.

- [ ] **Step 3: Implement complete ordered universe and independent supervisors**

```python
async def _supervise_stream(
    self, provider_name: str, provider: Any, symbols: tuple[str, ...]
) -> None:
    attempt = 0
    while self._started:
        await self._provider_status(provider_name, "connecting")
        try:
            async for quote in provider.stream(symbols):
                await self._accept(quote)
                attempt = 0
            state, retryable = "disconnected", True
        except asyncio.CancelledError:
            raise
        except ProviderError as error:
            await self._provider_status(provider_name, error.category)
            state, retryable = error.category, error.retryable
        if not retryable:
            return
        await self._provider_status(provider_name, state)
        await asyncio.sleep(RECONNECT_DELAYS[min(attempt, len(RECONNECT_DELAYS) - 1)])
        attempt += 1

async def _supervise(self) -> None:
    assignments = self.provider_assignments()
    tasks = [
        asyncio.create_task(self._supervise_stream(name, provider, assignments[name]))
        for name, provider in self._configured_streams()
        if assignments[name]
    ]
    if self.fallback is not None:
        tasks.append(asyncio.create_task(self._poll_fallback()))
    await asyncio.gather(*tasks)
```

Each stream owns its reconnect loop and provider-specific status events. A non-retryable error stops only that provider. `stop()` cancels and awaits the complete task tree. The fallback poll examines the full ordered universe and requests only missing or non-realtime regular-session symbols.

- [ ] **Step 4: Add failure-isolation and lifecycle tests**

Cover Alpaca failure while Finnhub continues, Finnhub failure while Alpaca continues, cancellation of both streams and poller, replan without leaked tasks, stale-only fallback, current closed-session no-repeat, and no duplicate quote broadcasts.

- [ ] **Step 5: Run QuoteHub GREEN**

Run: `backend/.venv/bin/pytest backend/tests/application/test_monitoring.py backend/tests/application/test_quote_hub.py -q`

Expected: all tests pass and no async task warnings remain.

### Task 5: Composition, health, and UI provenance

**Files:**
- Modify: `backend/src/us_stock_quant/application/container.py`
- Modify: `backend/src/us_stock_quant/application/provider_health.py`
- Modify: `backend/tests/application/test_provider_health.py`
- Modify: `backend/tests/api/test_async_runs.py`
- Modify: `frontend/src/api/useQuotes.ts`
- Modify: `frontend/src/api/useQuotes.test.tsx`
- Modify: `frontend/src/components/LiveQuote.tsx`
- Modify: `frontend/src/components/LiveQuote.test.tsx`
- Modify: `frontend/src/components/ProviderHealthPanel.tsx`
- Modify: `frontend/src/components/ProviderHealthPanel.test.tsx`

**Interfaces:**
- Container configures Finnhub from the existing `FINNHUB_API_KEY` and Massive from `MASSIVE_API_KEY`.
- `realtime_enabled` is true when Alpaca or Finnhub is configured.
- The browser connects to the Northstar quote stream when either realtime provider is configured.

- [ ] **Step 1: Write failing composition and health tests**

```python
def test_health_reports_secondary_stream_and_eod_validator() -> None:
    providers = {item["provider"]: item for item in service.status()["providers"]}
    assert providers["finnhub"]["usage"]["streaming_limit"] == 50
    assert providers["massive"]["role"] == "official_eod_crosscheck"
```

Verify configured/pending/healthy states, actual assigned counts, actual successful close-validator provider, and safe fixed messages.

- [ ] **Step 2: Write failing frontend behavior tests**

```tsx
it("connects when Finnhub is configured without Alpaca", async () => {
  renderHook(() => useQuotes(["AAPL"], options));
  await waitFor(() => expect(stream.connect).toHaveBeenCalledOnce());
});

it("labels Finnhub and Massive without calling them realtime incorrectly", () => {
  render(<LiveQuote quote={finnhubQuote} referencePrice={200} />);
  expect(screen.getByText("Finnhub")).toBeInTheDocument();
});
```

- [ ] **Step 3: Run selected tests and verify RED**

Run: `backend/.venv/bin/pytest backend/tests/application/test_provider_health.py backend/tests/api/test_async_runs.py -q && cd frontend && npm test -- --run src/api/useQuotes.test.tsx src/components/LiveQuote.test.tsx src/components/ProviderHealthPanel.test.tsx`

Expected: failures for missing providers, Finnhub-only stream connection, and missing labels.

- [ ] **Step 4: Implement composition and UI GREEN**

Construct `FinnhubQuoteProvider` once for quote use and keep the existing news adapter separate. Construct `CloseValidatorCascade` in order Massive then Twelve. Add fixed Chinese health-panel copy without exposing provider exception text.

- [ ] **Step 5: Verify selected tests**

Run the Step 3 command again.

Expected: all selected backend and frontend tests pass.

### Task 6: Sixty-symbol acceptance, operations, and final gates

**Files:**
- Modify: `backend/tests/integration/test_live_quote_coverage.py`
- Modify: `frontend/src/features/screening/ScreeningPage.test.tsx`
- Create: `e2e/quote-coverage.spec.ts`.
- Modify: `docs/operations.md`
- Modify: `README.md`

**Interfaces:**
- End-to-end guarantee: 60 live screening rows always render a positive traceable price when quotes are empty, and provider availability never mutates ranking.

- [ ] **Step 1: Write failing acceptance tests**

```python
def test_sixty_symbol_quote_outage_preserves_screening_and_reference_prices(
    live_client: TestClient,
) -> None:
    before = live_client.get("/api/v1/screening/latest").json()
    assert len(before["rows"]) == 60
    assert all(row["reference_price"] > 0 for row in before["rows"])
    symbols = ",".join(row["ticker"] for row in before["rows"])
    response = live_client.get("/api/v1/quotes", params={"symbols": symbols}).json()
    assert response["quotes"] == []
    after = live_client.get("/api/v1/screening/latest").json()
    assert after == before
```

Frontend/E2E must assert 60 rendered prices, zero `不可用`, zero `已过期`, source/time labels, no horizontal overflow at 390px, and unchanged rank/factor values before and after quote events.

- [ ] **Step 2: Run acceptance tests and verify RED where implementation is incomplete**

Run focused backend, frontend, and Playwright quote-coverage tests. Record the exact failures before production changes needed by this task.

- [ ] **Step 3: Complete minimal acceptance wiring and operations documentation**

Document `MASSIVE_API_KEY`, the existing Finnhub token reuse, personal-use licensing, exact source order, no-full-SIP caveat, provider health interpretation, and recovery commands. Do not document credentials or sample secret values.

- [ ] **Step 4: Run fresh full verification**

Run:

```bash
make verify
make e2e
node scripts/verify-no-secret.mjs
git diff --check -- us-stock-quant
```

Expected: backend and frontend tests, Ruff, typecheck, production build, E2E, secret scan, and diff check all exit 0; only explicitly documented opt-in live-network tests may skip.

- [ ] **Step 5: Browser acceptance against the local services**

At 1440×1000 and 390×844, open `/screening`, verify 60 traceable prices, zero unusable price labels, responsive containment, provider-health details, and no console errors. During an injected provider outage, verify prices fall back without changing ranks.

- [ ] **Step 6: Commit and push only scoped files**

Stage the exact files changed by this plan from `/Users/weiyuan/jinrong`, commit with `feat: add layered quote coverage`, split the `us-stock-quant` subtree, push the split SHA to remote `us-stock/main`, and verify `refs/heads/main` matches that SHA.
