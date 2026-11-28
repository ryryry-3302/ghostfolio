"""Benchmark engine tests (hand-computed expectations)."""

import datetime as dt
import unittest

from gf_analytics.core.benchmark import (MarketSeries, SimulationConfig, opening_flow, simulate, total_return_returns,
                                        total_return_returns_reporting)
from gf_analytics.core.performance import period_metrics
from gf_analytics.core.twr import chain
from gf_analytics.core.valuation import ExternalFlow

D = dt.date


def fx_const(rates):
    def fx(a, b, day):
        if a == b:
            return 1.0
        return rates[(a, b)] if (a, b) in rates else 1.0 / rates[(b, a)]
    return fx


# Mon 4 Jan .. Fri 8 Jan 2021 trading days; 9-10 Jan weekend
SERIES = MarketSeries("USD", [(D(2021, 1, 4), 100.0), (D(2021, 1, 5), 100.0), (D(2021, 1, 6), 98.0),
                              (D(2021, 1, 7), 99.0), (D(2021, 1, 8), 110.0), (D(2021, 1, 11), 121.0)],
                      dividends={D(2021, 1, 6): 2.0})


class TotalReturnTests(unittest.TestCase):
    def test_dividend_added_net_of_withholding(self):
        r = total_return_returns(SERIES, 0.30)
        # ex-date: price 100 -> 98 with a 2.00 dividend, 1.40 net: (98 + 1.4)/100 - 1 = -0.6%
        self.assertAlmostEqual(r[D(2021, 1, 6)], -0.006)
        gross = total_return_returns(SERIES, 0.0)
        self.assertAlmostEqual(gross[D(2021, 1, 6)], 0.0)
        # whole period, gross: 1.00 * (99/98) * (110/99) * (121/110) = 121/98
        self.assertAlmostEqual(chain(gross), 121 / 98 - 1)


    def test_reporting_currency_index_includes_fx_and_matches_simulation(self):
        rates = {D(2021, 1, d): 1.30 + 0.01 * d for d in range(1, 12)}  # USD->SGD drifts daily
        def fx(a, b, day):
            if a == b:
                return 1.0
            r = rates[day]
            return r if (a, b) == ("USD", "SGD") else 1.0 / r
        r = total_return_returns_reporting(SERIES, 0.3, fx, "SGD", D(2021, 1, 4), D(2021, 1, 11))
        # Weekend days carry FX moves: Sat 9 Jan return = rate(9)/rate(8) - 1
        self.assertAlmostEqual(r[D(2021, 1, 9)], rates[D(2021, 1, 9)] / rates[D(2021, 1, 8)] - 1)
        flows = [ExternalFlow(D(2021, 1, 4), 1000.0, "SGD", "DEPOSIT")]
        v = simulate(flows, SERIES, SimulationConfig(withholding_tax=0.3), fx, "SGD", D(2021, 1, 11))
        m = period_metrics(v, D(2021, 1, 3), D(2021, 1, 11))
        self.assertAlmostEqual(m.twr_cumulative, chain(r), places=10)


class SimulationTests(unittest.TestCase):
    def test_weekend_deposit_buys_next_trading_day_with_fx(self):
        flows = [ExternalFlow(D(2021, 1, 2), 1350.0, "SGD", "DEPOSIT")]  # Saturday
        v = simulate(flows, SERIES, SimulationConfig(), fx_const({("USD", "SGD"): 1.35}), "SGD", D(2021, 1, 5))
        by = {d.date: d for d in v.days}
        self.assertAlmostEqual(by[D(2021, 1, 2)].cash, 1350.0)          # waits in cash
        self.assertAlmostEqual(by[D(2021, 1, 2)].securities, 0.0)
        self.assertAlmostEqual(v.positions["units"], 10.0)              # 1000 USD / 100
        self.assertAlmostEqual(by[D(2021, 1, 4)].total, 1350.0)
        self.assertAlmostEqual(by[D(2021, 1, 2)].flow, 1350.0)

    def test_dividend_reinvested_net_of_withholding(self):
        flows = [ExternalFlow(D(2021, 1, 4), 1000.0, "USD", "DEPOSIT")]
        v = simulate(flows, SERIES, SimulationConfig(withholding_tax=0.3), fx_const({}), "USD", D(2021, 1, 11))
        # 10 units; ex-date 6 Jan: 10 * 2 * 0.7 = 14 USD reinvested at 98 -> +0.142857 units
        self.assertAlmostEqual(v.positions["units"], 10 + 14 / 98)
        self.assertAlmostEqual(v.positions["dividends_net"], 14.0)
        self.assertAlmostEqual(v.days[-1].total, (10 + 14 / 98) * 121)
        # With a single deposit and no fees the simulated TWR equals the total-return index
        m = period_metrics(v, D(2020, 12, 31), D(2021, 1, 11))
        self.assertAlmostEqual(m.twr_cumulative, chain(total_return_returns(SERIES, 0.3)), places=10)

    def test_fees_and_whole_shares_keep_remainder_in_cash(self):
        flows = [ExternalFlow(D(2021, 1, 4), 1055.0, "USD", "DEPOSIT"),
                 ExternalFlow(D(2021, 1, 7), 100.0, "USD", "DEPOSIT")]
        cfg = SimulationConfig(fee_fixed=2.0, fractional=False)
        v = simulate(flows, SERIES, cfg, fx_const({}), "USD", D(2021, 1, 7))
        # Jan 4: 1055 - 2 fee = 1053 -> 10 shares @100, 53 cash
        # Jan 6: dividend 10 * 2 = 20 -> cash 73 (whole shares: not reinvested immediately)
        # Jan 7: deposit 100 -> cash 173 - 2 fee = 171 -> 1 share @99 -> cash 72
        self.assertEqual(v.positions["units"], 11)
        self.assertAlmostEqual(v.positions["cash"], 72.0)
        self.assertAlmostEqual(v.positions["fees_paid"], 4.0)
        self.assertAlmostEqual(v.days[-1].total, 11 * 99 + 72)

    def test_withdrawal_sells_units(self):
        flows = [ExternalFlow(D(2021, 1, 4), 1000.0, "USD", "DEPOSIT"),
                 ExternalFlow(D(2021, 1, 8), 220.0, "USD", "WITHDRAWAL")]
        v = simulate(flows, SERIES, SimulationConfig(dividend_policy="cash"), fx_const({}), "USD", D(2021, 1, 8))
        # cash policy: dividend 20 USD kept as cash; withdrawal 220 takes 20 cash + 200/110 units
        self.assertAlmostEqual(v.positions["units"], 10 - 200 / 110)
        self.assertAlmostEqual(v.positions["cash"], 0.0)
        self.assertAlmostEqual(v.days[-1].flow, -220.0)

    def test_matches_real_portfolio_xirr_definition(self):
        # Same flows as a real portfolio; XIRR of the simulation uses identical dates/amounts.
        flows = [ExternalFlow(D(2021, 1, 4), 1000.0, "USD", "DEPOSIT"),
                 ExternalFlow(D(2021, 1, 8), 1100.0, "USD", "DEPOSIT")]
        v = simulate(flows, SERIES, SimulationConfig(), fx_const({}), "USD", D(2021, 1, 11))
        m = period_metrics(v, D(2020, 12, 31), D(2021, 1, 11))
        self.assertAlmostEqual(m.net_flows, 2100.0)
        self.assertAlmostEqual(m.value_end, v.days[-1].total)
        self.assertIsNotNone(m.xirr)

    def test_opening_flow_for_subperiod(self):
        self.assertEqual(opening_flow(0, D(2021, 1, 1), "SGD"), [])
        f = opening_flow(500.0, D(2021, 1, 1), "SGD")[0]
        self.assertEqual((f.amount, f.kind), (500.0, "DEPOSIT"))


if __name__ == "__main__":
    unittest.main()
