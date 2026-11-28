import datetime as dt
import unittest

from gf_analytics.core.networth import BalanceAccount, BalanceEntry, classify, net_worth

D = dt.date


def fx(a, b, day):
    rates = {("USD", "SGD"): 1.3 if day < D(2026, 1, 10) else 1.25}
    return rates[(a, b)]


class NetWorth(unittest.TestCase):
    def test_classify(self):
        self.assertEqual(classify("CPF + PSEA"), "retirement")
        self.assertEqual(classify("401k"), "retirement")
        self.assertEqual(classify("Savings bank"), "cash")
        self.assertEqual(classify("US checking"), "cash")
        self.assertEqual(classify("Mycpfaccount"), "cash")  # word match only

    def test_carry_forward_fx_and_split(self):
        accts = [BalanceAccount("p", "Savings", "SGD", "cash"), BalanceAccount("c", "US checking", "USD", "cash"),
                 BalanceAccount("r", "CPF", "SGD", "retirement")]
        entries = [BalanceEntry("p", D(2025, 12, 31), 1000), BalanceEntry("p", D(2026, 1, 5), 1500),
                   BalanceEntry("c", D(2026, 1, 3), 100), BalanceEntry("r", D(2026, 1, 20), 50)]
        inv = {D(2026, 1, 1): 10000, D(2026, 1, 2): 10100, D(2026, 1, 15): 11000}
        flows = {D(2026, 1, 15): 500}
        out = net_worth(inv, flows, accts, entries, fx, "SGD", D(2026, 1, 1), D(2026, 1, 20))
        s, dates = out["series"], out["dates"]
        k = dates.index("2026-01-04")
        self.assertEqual(s["cash"][0], 1000)                 # entry before start carried in
        self.assertAlmostEqual(s["cash"][k], 1000 + 100 * 1.3)
        self.assertAlmostEqual(s["cash"][-1], 1500 + 100 * 1.25)   # FX of that day
        self.assertEqual(s["retirement"][-2], 0)
        self.assertEqual(s["retirement"][-1], 50)
        self.assertEqual(s["investments"][dates.index("2026-01-10")], 10100)
        sm = out["summary"]
        self.assertAlmostEqual(sm["total_end"], 11000 + 1625 + 50)
        self.assertAlmostEqual(sm["investment_gain"], 11000 - 10000 - 500)
        self.assertAlmostEqual(sm["investment_gain"] + sm["savings_and_other"], sm["change"])
        self.assertEqual([r["name"] for r in out["accounts"]], ["Savings", "US checking", "CPF"])
        self.assertEqual(out["warnings"], [])

    def test_stale_warning_and_empty_accounts(self):
        accts = [BalanceAccount("p", "Savings", "SGD", "cash"), BalanceAccount("e", "Empty", "SGD", "cash")]
        out = net_worth({}, {}, accts, [BalanceEntry("p", D(2026, 1, 1), 10)], fx, "SGD", D(2026, 1, 1), D(2026, 3, 1))
        self.assertEqual(len(out["accounts"]), 1)
        self.assertEqual(len(out["warnings"]), 1)


if __name__ == "__main__":
    unittest.main()
