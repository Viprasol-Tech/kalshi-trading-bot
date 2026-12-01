# Changelog

All notable changes to this project are documented here. The format is based on
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and this project
adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Fixed
- Live orders now use Kalshi's create-order-v2 endpoint (`POST /portfolio/events/orders`).
  The legacy `POST /portfolio/orders` returns `410 Gone` since June 2026, so live
  trading could not place orders. `OrderRequest.to_v2_payload()` maps buy/sell YES/NO
  to the YES-book `bid`/`ask` side with fixed-point `count`/`price` strings, and adds
  `self_trade_prevention_type`, `reduce_only` (IOC only) and `order_group_id`.
- Cancels use `DELETE /portfolio/events/orders/{id}` (pass the ticker to route to the
  right shard) and return the cancelled count.
- Market, order, position and order-book responses are read from the v2 fixed-point
  fields (`*_dollars`, `*_fp`) with `Decimal`; the integer-cent fields Kalshi removed in
  March-April 2026 previously parsed as empty, so positions looked flat.
- The client no longer doubles the `/trade-api/v2` prefix on request paths.

### Added
- Ed25519 API keys (Kalshi's default) alongside RSA-PSS.
- `exchange/fixed_point.py`: exact parsing/formatting helpers and `price_ranges` tick-grid
  snapping; orders can be checked against a market's grid before sending.

### Changed
- REST defaults to the `external-api.kalshi.com` / `external-api.demo.kalshi.co` hosts.
- `KalshiClient.cancel_order` returns a `Decimal` count instead of an `Order`.
- `Order` exposes v2 fields (`book_side`, `outcome_side`, `yes_price_dollars`, `*_count_fp`)
  instead of the removed integer fields.

## [0.2.0] - 2025

### Added
- Three new example strategies: `MeanReversion` (Bollinger-style fade),
  `ArbitrageYesNo` (YES+NO < 100c lock-in), and `FairValue` (Kelly-sized edge).
- Backtest performance metrics module (`backtesting/metrics.py`): annualised
  Sharpe ratio, max drawdown, volatility, win rate and profit factor.
- `BacktestReport` with per-trade PnL accounting, fills log, fee modelling,
  optional risk-manager screening, and a `summary()` dict.
- Rich console report renderer (`backtesting/report.py`).
- Deterministic synthetic data generator (`backtesting/data.py`) for offline
  backtests and demos.
- Richer exchange models: `Fill`, `OrderBook` / `OrderBookLevel`, `Portfolio`,
  plus `Position.unrealized_pnl` and `Balance.balance_dollars` helpers.
- New CLI subcommands: `strategies` (list bundled strategies) and `backtest`
  (run a strategy on synthetic data and print a metrics report).
- Nested, env-overridable `RiskSettings` (`KALSHI_RISK__*`) wired into the CLI
  via `RiskManager.from_settings`; configurable engine `poll_interval`.
- `examples/backtest_demo.py` runnable script.

### Changed
- `Backtester.run` now returns the richer `BacktestReport` (`BacktestResult`
  remains as a backwards-compatible alias).
- API key IDs are whitespace-trimmed and core settings are bounds-validated.

## [0.1.0] - 2025

### Added
- Kalshi RSA-PSS request signing (`exchange/auth.py`).
- Async REST client: markets, order book, balance, positions, order create/cancel.
- WebSocket client for real-time channels (`orderbook_delta`, `ticker`, `trade`, `fill`).
- Pluggable `Strategy` base class with `MarketMaker` and `Momentum` examples.
- Risk manager with pre-trade limits and fractional-Kelly position sizing.
- Snapshot-replay backtester with summary metrics.
- Typer CLI (`markets`, `balance`, `run`) with dry-run by default.
- Typed configuration via pydantic-settings (demo/prod environments).
- Tooling: ruff, mypy (strict), pytest, pre-commit, Docker, GitHub Actions CI, mkdocs.

[Unreleased]: https://github.com/Viprasol-Tech/kalshi-trading-bot/compare/v0.2.0...HEAD
[0.2.0]: https://github.com/Viprasol-Tech/kalshi-trading-bot/compare/v0.1.0...v0.2.0
[0.1.0]: https://github.com/Viprasol-Tech/kalshi-trading-bot/releases/tag/v0.1.0
