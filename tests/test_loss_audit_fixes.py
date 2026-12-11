import unittest
from unittest.mock import MagicMock
from bot.core.safety_checks import SafetyGatekeeper
from bot.core.position_manager import LadderedTrailingManager
from bot.config.settings import Config


class TestLossAuditFixes(unittest.TestCase):
    def test_broker_realized_pnl_does_not_double_count_open_m2m(self):
        mock_api = MagicMock()
        mock_api.position.return_value = {
            "status": True,
            "data": [
                {
                    "tradingsymbol": "NIFTY26D1525600PE",
                    "buyqty": 65,
                    "sellqty": 0,
                    "buyavgprice": 141.35,
                    "sellavgprice": 0.0,
                    "realisedprice": 0.0,
                    "realisedpnl": -2944.50,  # m2m unrealized loss
                }
            ],
        }
        gatekeeper = SafetyGatekeeper(mock_api, dry_run=False)
        realized = gatekeeper.get_broker_realized_pnl()
        self.assertEqual(realized, 0.0)

    def test_breakeven_threshold_capped_at_20_pts(self):
        mock_om = MagicMock()
        mock_om.dry_run = True
        mock_df = MagicMock()
        mgr = LadderedTrailingManager(mock_om, mock_df)

        pos = {
            "id": "t454",
            "symbol": "NIFTY26D1525600PE",
            "token": "12345",
            "qty": 65,
            "entry_price": 140.0,
            "sl_price": 105.0,
            "initial_risk": 49.45,
            "atr": 49.45,
            "ladder_stage": 0,
        }
        # +21 pts up should trigger Stage 0.5 Breakeven (capped at +20 pts), instead of waiting for +49.45 pts
        mgr.update_trailing_sl("GAMMA_BLAST", pos, ltp=161.0)
        self.assertEqual(pos["ladder_stage"], 0.5)
        self.assertEqual(pos["sl_price"], 142.0)

    def test_small_tier_sl_pct_tightened(self):
        tier = Config.get_tier(60000.0)
        self.assertEqual(tier.name, "SMALL")
        self.assertEqual(tier.sl_pct, 0.25)


if __name__ == "__main__":
    unittest.main()
