import datetime as dt
import unittest

from gf_analytics.core.reconcile import anchor_cash
from gf_analytics.core.valuation import DayValue, Valuation

D = dt.date


def val():
    days = [DayValue(D(2026, 1, d), 1000.0, 100.0 + d, 0.0) for d in range(1, 11)]
    return Valuation(days=days, positions={"X": 1.0})


class AnchorCash(unittest.TestCase):
    def test_no_observations_is_identity(self):
        v = val()
        out, rec = anchor_cash(v, {})
        self.assertIs(out, v)
        self.assertEqual(rec, [])

    def test_offset_applies_from_observation_until_next(self):
        out, rec = anchor_cash(val(), {D(2026, 1, 4): 50.0, D(2026, 1, 8): 120.0})
        cash = [d.cash for d in out.days]
        self.assertEqual(cash[:3], [101.0, 102.0, 103.0])          # before: unchanged
        self.assertEqual(cash[3], 50.0)                             # observation day = actual
        self.assertEqual(cash[5], 106.0 + (50.0 - 104.0))           # reconstructed moves + offset
        self.assertEqual(cash[7], 120.0)
        self.assertEqual(cash[9], 110.0 + (120.0 - 108.0))
        self.assertEqual([round(r["difference"], 6) for r in rec], [-54.0, 12.0])
        self.assertEqual(out.days[3].securities, 1000.0)            # securities untouched

    def test_observations_outside_range_ignored(self):
        out, rec = anchor_cash(val(), {D(2025, 12, 1): 0.0, D(2026, 2, 1): 0.0})
        self.assertEqual(rec, [])
        self.assertEqual(out.days[-1].cash, 110.0)


if __name__ == "__main__":
    unittest.main()
