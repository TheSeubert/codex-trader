from pathlib import Path

from codex_trader.config.settings import historical_level_detection_config, load_config


def test_load_config_reads_historical_level_lookback_days(tmp_path: Path) -> None:
    config_path = tmp_path / "config.yaml"
    config_path.write_text(
        "\n".join(
            [
                "alpaca_key: test-key",
                "alpaca_secret: test-secret",
                "historical_level_lookback_days: 365",
            ]
        ),
        encoding="utf-8",
    )

    config = load_config(config_path)

    assert config.historical_level_lookback_days == 365


def test_historical_level_detection_config_returns_shared_defaults() -> None:
    config = historical_level_detection_config()

    assert config.swing_window == 2
    assert config.cluster_tolerance_pct == 0.003
    assert config.near_price_band_pct == 0.04
    assert config.min_touches == 2
    assert config.max_levels == 12
