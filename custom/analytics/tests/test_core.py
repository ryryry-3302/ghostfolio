"""Unit tests for the analytics core. Run from custom/analytics: python3 -m unittest discover -s tests -t ."""

import datetime as dt
import unittest

from gf_analytics.core.performance import period_metrics, report
from gf_analytics.core.twr import annualize, chain, daily_returns
from gf_analytics.core.valuation import Activity, ExternalFlow, PriceBook, Split, value_portfolio
from gf_analytics.core.xirr import period_return_from_annual, xirr

D = dt.date


def fx_table(rates):
    """rates: {(from, to): rate} constant over time."""
    def fx(a, b, day):
        if a == b:
            return 1.0
        if (a, b) in rates:
            return rates[(a, b)]
        return 1.0 / rates[(b, a)]
    return fx


class XirrTests(unittest.TestCase):
    def test_simple_one_year(self):
        self.assertAlmostEqual(xirr([(D(2021, 1, 1), -1000), (D(2022, 1, 1), 1100)]), 0.10, places=8)

    def test_excel_documentation_example(self):
        # Microsoft's XIRR documentation example: result 0.373362535
        flows = [(D(2008, 1, 1), -10000), (D(2008, 3, 1), 2750), (D(2008, 10, 30), 4250),
                 (D(2009, 2, 15), 3250), (D(2009, 4, 1), 2750)]
        self.assertAlmostEqual(xirr(flows), 0.373362535, places=6)

    def test_negative_return_and_undefined_cases(self):
        self.assertAlmostEqual(xirr([(D(2021, 1, 1), -1000), (D(2022, 1, 1), 800)]), -0.2, places=8)
        self.assertIsNone(xirr([(D(2021, 1, 1), -1000)]))
        self.assertIsNone(xirr([(D(2021, 1, 1), 1000), (D(2022, 1, 1), 1000)]))
        self.assertIsNone(xirr([]))

    def test_same_day_flows_are_merged(self):
        r = xirr([(D(2021, 1, 1), -600), (D(2021, 1, 1), -400), (D(2022, 1, 1), 1100)])
        self.assertAlmostEqual(r, 0.10, places=8)

    def test_deannualize(self):
        self.assertAlmostEqual(period_return_from_annual(0.21, 730), 0.4641, places=4)


class TwrTests(unittest.TestCase):
    def test_flow_does_not_distort_twr(self):
        # Day1 deposit 100 -> value 100. Day2 value 110 (+10%). Day3 deposit 1000 at start,
        # value 1221 (+10% on 1110). Day4 value 1221 (0%). TWR = 1.1*1.1 - 1 = 21%.
        values = {D(2021, 1, 1): 100, D(2021, 1, 2): 110, D(2021, 1, 3): 1221, D(2021, 1, 4): 1221}
        flows = {D(2021, 1, 1): 100, D(2021, 1, 3): 1000}
        dr = daily_returns(values, flows)
        self.assertAlmostEqual(chain(dr.returns), 0.21, places=10)
        self.assertEqual(dr.undefined_days, [])

    def test_subperiod_chaining_and_annualize(self):
        returns = {D(2021, 1, 2): 0.1, D(2021, 1, 3): -0.5, D(2021, 1, 4): 1.0}
        self.assertAlmostEqual(chain(returns, D(2021, 1, 2), D(2021, 1, 4)), 0.0)
        self.assertIsNone(chain(returns, D(2022, 1, 1)))
        self.assertIsNone(annualize(0.1, 200))
        self.assertAlmostEqual(annualize(0.21, 730), 0.1, places=10)

    def test_undefined_day_flagged(self):
        # Day 1: value -5 with nothing invested -> undefined. Day 2: base -5 + 10 = 5 -> +100%.
        dr = daily_returns({D(2021, 1, 1): -5.0, D(2021, 1, 2): 10.0}, {D(2021, 1, 2): 10})
        self.assertEqual(dr.undefined_days, [D(2021, 1, 1)])
        self.assertAlmostEqual(dr.returns[D(2021, 1, 2)], 1.0)


class ValuationTests(unittest.TestCase):
    def setUp(self):
        self.prices = PriceBook({
            "Y:ETF": [(D(2021, 1, 4), 25.0), (D(2021, 1, 6), 30.0)],   # split-adjusted (4:1 on Jan 5)
        })
        self.splits = {"Y:ETF": [Split(D(2021, 1, 5), 4, 1)]}
        self.fx = fx_table({("USD", "SGD"): 1.5})

    def test_split_fees_dividends_cash_and_fx(self):
        acts = [
            Activity(D(2021, 1, 4), 0, "BUY", "Y:ETF", "USD", 2, 100.0, 1.0),      # 2 pre-split = 8 now
            Activity(D(2021, 1, 6), 0, "DIVIDEND", "Y:ETF", "USD", 8, 0.5, 0.0),   # 4 USD
            Activity(D(2021, 1, 7), 0, "SELL", "Y:ETF", "USD", 4, 30.0, 1.0),
        ]
        flows = [ExternalFlow(D(2021, 1, 1), 450.0, "SGD", "DEPOSIT")]
        v = value_portfolio(acts, flows, self.splits, self.prices, self.fx, "SGD", D(2021, 1, 7))
        by = {d.date: d for d in v.days}
        self.assertEqual(by[D(2021, 1, 1)].total, 450.0)
        # Jan 4: cash 450 - 201*1.5 = 148.5; 8 units * 25 * 1.5 = 300
        self.assertAlmostEqual(by[D(2021, 1, 4)].cash, 148.5)
        self.assertAlmostEqual(by[D(2021, 1, 4)].securities, 300.0)
        # Jan 6: price 30 -> 8*30*1.5 = 360; dividend 4 USD -> +6 SGD cash
        self.assertAlmostEqual(by[D(2021, 1, 6)].securities, 360.0)
        self.assertAlmostEqual(by[D(2021, 1, 6)].cash, 154.5)
        # Jan 7: sell 4 @30 - 1 fee = 119 USD -> +178.5 SGD; 4 units left
        self.assertAlmostEqual(by[D(2021, 1, 7)].cash, 333.0)
        self.assertAlmostEqual(by[D(2021, 1, 7)].securities, 180.0)
        self.assertEqual(v.positions, {"Y:ETF": 4.0})
        self.assertEqual(by[D(2021, 1, 1)].flow, 450.0)

    def test_transfers_cancel_at_consolidated_level_but_count_per_account(self):
        flows = [ExternalFlow(D(2021, 1, 1), 100, "SGD", "DEPOSIT", "A"),
                 ExternalFlow(D(2021, 1, 2), 40, "SGD", "TRANSFER_OUT", "A"),
                 ExternalFlow(D(2021, 1, 2), 40, "SGD", "TRANSFER_IN", "B")]
        cons = value_portfolio([], flows, {}, self.prices, self.fx, "SGD", D(2021, 1, 2))
        self.assertEqual(cons.flows(), {D(2021, 1, 1): 100})
        a = value_portfolio([], flows, {}, self.prices, self.fx, "SGD", D(2021, 1, 2), account_id="A")
        self.assertEqual(a.flows(), {D(2021, 1, 1): 100, D(2021, 1, 2): -40})
        self.assertAlmostEqual(a.days[-1].total, 60)

    def test_missing_price_falls_back_to_trade_price_and_warns(self):
        acts = [Activity(D(2021, 1, 1), 0, "BUY", "M:GF_X", "USD", 1, 10.0, 0.0)]
        v = value_portfolio(acts, [], {}, self.prices, self.fx, "USD", D(2021, 1, 2))
        self.assertAlmostEqual(v.days[-1].securities, 10.0)
        self.assertTrue(any("no market price" in w for w in v.warnings))

    def test_negative_cash_is_reported(self):
        acts = [Activity(D(2021, 1, 4), 0, "BUY", "Y:ETF", "USD", 1, 100.0, 0.0)]
        flows = [ExternalFlow(D(2021, 1, 10), 150, "USD", "DEPOSIT")]
        v = value_portfolio(acts, flows, self.splits, self.prices, self.fx, "USD", D(2021, 1, 10))
        self.assertTrue(any("negative" in w for w in v.warnings))


class PerformanceTests(unittest.TestCase):
    def test_xirr_equals_twr_with_single_deposit(self):
        # One deposit, no further flows: money- and time-weighted returns coincide.
        prices = PriceBook({"Y:A": [(D(2021, 1, 1), 100.0), (D(2022, 1, 1), 120.0)]})
        acts = [Activity(D(2021, 1, 1), 0, "BUY", "Y:A", "USD", 10, 100.0, 0.0)]
        flows = [ExternalFlow(D(2021, 1, 1), 1000, "USD", "DEPOSIT")]
        v = value_portfolio(acts, flows, {}, prices, fx_table({}), "USD", D(2022, 1, 1))
        m = period_metrics(v, D(2020, 1, 1), D(2022, 1, 1))
        self.assertAlmostEqual(m.twr_cumulative, 0.2, places=10)
        self.assertAlmostEqual(m.xirr, 0.2, places=8)
        self.assertAlmostEqual(m.gain, 200.0)
        self.assertEqual(m.net_flows, 1000.0)

    def test_subperiod_uses_opening_value(self):
        prices = PriceBook({"Y:A": [(D(2021, 1, 1), 100.0), (D(2021, 7, 1), 110.0), (D(2022, 1, 1), 121.0)]})
        acts = [Activity(D(2021, 1, 1), 0, "BUY", "Y:A", "USD", 10, 100.0, 0.0)]
        flows = [ExternalFlow(D(2021, 1, 1), 1000, "USD", "DEPOSIT")]
        v = value_portfolio(acts, flows, {}, prices, fx_table({}), "USD", D(2022, 1, 1))
        m = period_metrics(v, D(2021, 7, 1), D(2022, 1, 1))
        self.assertAlmostEqual(m.value_start, 1100.0)
        self.assertAlmostEqual(m.twr_cumulative, 0.1, places=10)
        self.assertIsNone(m.twr_annualized)  # < 1 year
        r = report(v, D(2020, 1, 1), D(2022, 1, 1))
        self.assertEqual(r["yearly"][0]["year"], 2021)
        # The 121 price is dated 2022-01-01, so 2021 earns 10% and 2022 (one day) another 10%.
        self.assertAlmostEqual(r["yearly"][0]["twr_cumulative"], 0.10, places=10)
        self.assertAlmostEqual(r["yearly"][1]["twr_cumulative"], 0.10, places=10)
        self.assertAlmostEqual(r["summary"]["twr_cumulative"], 0.21, places=10)
        self.assertEqual(r["series"][0]["twr_index"], 100.0)


if __name__ == "__main__":
    unittest.main()
