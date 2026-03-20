from alpaca.data.enums import OptionsFeed

from codex_trader.adapters.alpaca.client import _options_feed_from_config


def test_options_feed_from_config_uses_opra_when_requested() -> None:
    assert _options_feed_from_config("opra") is OptionsFeed.OPRA


def test_options_feed_from_config_defaults_to_indicative() -> None:
    assert _options_feed_from_config("anything-else") is OptionsFeed.INDICATIVE
