import unittest
from unittest.mock import MagicMock
from bot.strategies.momentum_strategy import MomentumStrategy


class TestMomentumBlackout(unittest.TestCase):
    def setUp(self):
        self.api = MagicMock()
        self.loader = MagicMock()
        self.strategy = MomentumStrategy(self.api, self.loader, dry_run=True)
        self.strategy.gatekeeper = MagicMock()
        self.strategy.order_manager = MagicMock()

    def test_enter_position_blocked_during_blackout(self):
        self.strategy.gatekeeper.is_blackout_period.return_value = True
        self.strategy.gatekeeper.check_max_daily_loss.return_value = True

        self.strategy.enter_position("08DEC2026", "CE")

        self.strategy.gatekeeper.is_blackout_period.assert_called_once()
        self.strategy.order_manager.place_smart_limit.assert_not_called()


if __name__ == "__main__":
    unittest.main()
