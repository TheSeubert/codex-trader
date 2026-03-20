"""Application settings and local configuration loading."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from codex_trader.strategies.levels import LevelDetectionConfig
from codex_trader.utils.time import EASTERN_TZ

DEFAULT_HISTORICAL_LEVEL_LOOKBACK_DAYS = 365


def historical_level_detection_config() -> LevelDetectionConfig:
    """Return the shared historical-level detection contract for all engines."""
    return LevelDetectionConfig(
        swing_window=2,
        cluster_tolerance_pct=0.003,
        near_price_band_pct=0.04,
        min_touches=2,
        max_levels=12,
    )


@dataclass(frozen=True)
class AlpacaConfig:
    """Credentials and API routing settings for Alpaca."""

    key: str
    secret: str
    paper: bool = True
    market_timezone: str = "America/New_York"
    data_feed: str = "indicative"

    @property
    def base_url(self) -> str:
        """Return the trading API base URL for the configured account mode."""
        if self.paper:
            return "https://paper-api.alpaca.markets"
        return "https://api.alpaca.markets"


@dataclass(frozen=True)
class RiskConfig:
    """Risk guardrails shared by live and replay trading."""

    max_trades_per_day: int = 3
    max_daily_loss: float = 500.0
    max_position_capital: float = 2100.0
    partial_take_profits: tuple[float, ...] = (0.20, 0.40, 0.50)
    daily_symbols: tuple[str, ...] = ("SPY", "QQQ", "IWM")


@dataclass(frozen=True)
class StorageConfig:
    """Storage configuration for local persistence."""

    database_path: Path = Path("data/trading.db")


@dataclass(frozen=True)
class AppConfig:
    """Top-level application settings."""

    alpaca: AlpacaConfig
    risk: RiskConfig
    storage: StorageConfig
    historical_level_lookback_days: int = DEFAULT_HISTORICAL_LEVEL_LOOKBACK_DAYS

    @property
    def market_timezone(self) -> str:
        """Return the canonical market timezone name."""
        return str(EASTERN_TZ)


def _read_yaml(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    content = yaml.safe_load(path.read_text()) or {}
    if not isinstance(content, dict):
        raise ValueError(f"Expected mapping in {path}, received {type(content).__name__}")
    return content


def load_config(config_path: Path | None = None) -> AppConfig:
    """Load application configuration from a local YAML file."""

    path = config_path or Path("config.yaml")
    raw = _read_yaml(path)

    alpaca_key = str(raw.get("alpaca_key", "")).strip()
    alpaca_secret = str(raw.get("alpaca_secret", "")).strip()
    if not alpaca_key or not alpaca_secret:
        raise ValueError(
            "Missing Alpaca credentials. Set alpaca_key and alpaca_secret in config.yaml."
        )

    alpaca = AlpacaConfig(
        key=alpaca_key,
        secret=alpaca_secret,
        paper=bool(raw.get("alpaca_paper", True)),
        data_feed=str(raw.get("alpaca_data_feed", "indicative")),
    )
    risk = RiskConfig(
        max_trades_per_day=int(raw.get("max_trades_per_day", 3)),
        max_daily_loss=float(raw.get("max_daily_loss", 500.0)),
        max_position_capital=float(raw.get("max_position_capital", 2100.0)),
    )
    storage = StorageConfig(
        database_path=Path(str(raw.get("database_path", "data/trading.db"))),
    )
    return AppConfig(
        alpaca=alpaca,
        risk=risk,
        storage=storage,
        historical_level_lookback_days=int(
            raw.get(
                "historical_level_lookback_days",
                DEFAULT_HISTORICAL_LEVEL_LOOKBACK_DAYS,
            )
        ),
    )
