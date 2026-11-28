"""Unit tests for the spreadsheet importer. Run: python3 -m unittest discover -s tests (from custom/importer)."""

import unittest

from gf_import.build import build
from gf_import.dividends import match_dividends

CONFIG = {
    "sources": {"transaction_sheets": ["T"]},
    "account": {"id": "acc-1", "name": "Test", "currency": "USD"},
    "securities": {
        "Fund": {"symbol": "FND", "currency": "USD", "withholdingTax": 0.3},
        "Delisted": {"symbol": "GF_DLS", "dataSource": "MANUAL", "currency": "USD",
                     "manualProfile": {"name": "Delisted Co"}},
    },
    "splits": [{"symbol": "FND", "dataSource": "YAHOO", "date": "2024-06-01", "numerator": 4, "denominator": 1}],
    "overrides": [{"sheet": "T", "row": 9, "comment": "fix", "tags": ["Quantity correction"]}],
}


def tx(row, date, typ, name="Fund", units=None, price=None, fee=0.0, split=1.0):
    return {"source_sheet": "T", "source_row": row, "date": date, "type": typ, "name": name,
            "units": units, "price": price, "fee": fee, "split_ratio": split, "remarks": ""}


class BuildTests(unittest.TestCase):
    def test_average_cost_and_split_positions(self):
        res = build(CONFIG, [
            tx(2, "2024-01-01", "Buy", units=10, price=100, fee=2),
            tx(3, "2024-02-01", "Sell", units=5, price=120, fee=2),
            tx(4, "2024-07-01", "Split", split=4),  # ignored, config split used instead
            tx(5, "2024-08-01", "Buy", units=4, price=30, fee=1),
        ])
        # cost: 1002 -> sell half -> 501 -> +121 = 622; units 5*4 + 4 = 24
        self.assertAlmostEqual(res.positions["FND"], 24)
        self.assertAlmostEqual(res.cost_basis["FND"], 622)
        self.assertEqual([a["type"] for a in res.import_file["activities"]], ["BUY", "SELL", "BUY"])
        self.assertTrue(any("split row" in i["message"] for i in res.issues))

    def test_same_day_order_preserved_via_seconds(self):
        res = build(CONFIG, [
            tx(3, "2024-01-01", "Sell", units=1, price=11),
            tx(2, "2024-01-01", "Buy", units=1, price=10),
        ])
        acts = res.import_file["activities"]
        self.assertEqual([a["type"] for a in acts], ["BUY", "SELL"])  # sheet row order, not input order
        self.assertLess(acts[0]["date"], acts[1]["date"])
        self.assertFalse([i for i in res.issues if i["level"] == "error"])

    def test_oversell_is_an_error(self):
        res = build(CONFIG, [tx(2, "2024-01-01", "Sell", units=1, price=10)])
        self.assertTrue(any(i["level"] == "error" and "exceeds" in i["message"] for i in res.issues))

    def test_dividend_keeps_amount_and_uses_held_quantity(self):
        res = build(CONFIG, [
            tx(2, "2024-01-01", "Buy", units=8, price=10),
            tx(3, "2024-03-01", "Div", units=1, price=4.0),  # recorded as 1 x total
        ])
        div = res.import_file["activities"][1]
        self.assertEqual(div["type"], "DIVIDEND")
        self.assertEqual(div["quantity"], 8)
        self.assertAlmostEqual(div["quantity"] * div["unitPrice"], 4.0)

    def test_zero_price_buy_tagged_promotional_and_unmapped_name_errors(self):
        res = build(CONFIG, [tx(2, "2024-01-01", "Buy", units=1, price=0), tx(3, "2024-01-02", "Buy", name="??", units=1, price=1)])
        names = {t["id"]: t["name"] for t in res.import_file["tags"]}
        self.assertIn("Promotional share", [names[t] for t in res.import_file["activities"][0]["tags"]])
        self.assertTrue(any("unmapped" in i["message"] for i in res.issues))

    def test_override_and_manual_profile(self):
        res = build(CONFIG, [tx(2, "2024-01-01", "Buy", name="delisted", units=1, price=1),
                             tx(9, "2024-01-02", "Sell", name="Delisted", units=1, price=2)])
        self.assertIn("fix", res.import_file["activities"][1]["comment"])
        self.assertEqual(res.import_file["assetProfiles"][0]["symbol"], "GF_DLS")
        self.assertEqual(res.import_file["assetProfiles"][0]["dataSource"], "MANUAL")


class DividendMatchTests(unittest.TestCase):
    def test_match_within_window_and_leftovers(self):
        events = [{"date": "2024-03-20T00:00:00Z", "quantity": 4, "unitPrice": 1.0},
                  {"date": "2024-06-20T00:00:00Z", "quantity": 4, "unitPrice": 1.0},
                  {"date": "2024-09-20T00:00:00Z", "quantity": 4, "unitPrice": 1.0}]
        recorded = [{"date": "2024-03-28T00:00:00Z", "amount": 2.8},
                    {"date": "2024-09-25T00:00:00Z", "amount": 2.8},
                    {"date": "2025-05-01T00:00:00Z", "amount": 1.0}]
        matched, unmatched, orphan = match_dividends(events, recorded, window_days=60)
        self.assertEqual([e["date"][:10] for e, _ in matched], ["2024-03-20", "2024-09-20"])
        self.assertEqual([e["date"][:10] for e in unmatched], ["2024-06-20"])
        self.assertEqual([r["date"][:10] for r in orphan], ["2025-05-01"])

    def test_prefers_closest_amount_over_earliest_date(self):
        # expected net = 11 * 0.676 * 0.7 = 5.2; a stray 1.06 entry paid earlier must not win
        ev = [{"date": "2021-06-24", "quantity": 11, "unitPrice": 0.676}]
        rec = [{"date": "2021-06-25", "amount": 1.06}, {"date": "2021-06-29", "amount": 5.2}]
        matched, unmatched, orphan = match_dividends(ev, rec, 60, 0, withholding_tax=0.3)
        self.assertEqual(matched[0][1]["amount"], 5.2)
        self.assertEqual([r["amount"] for r in orphan], [1.06])

    def test_backward_window_catches_provider_ex_date_after_payment(self):
        ev = [{"date": "2021-04-27", "quantity": 100, "unitPrice": 0.02158}]
        rec = [{"date": "2021-03-15", "amount": 2.16}]
        self.assertEqual(len(match_dividends(ev, rec, 60, 0)[0]), 0)
        self.assertEqual(len(match_dividends(ev, rec, 60, 45)[0]), 1)

    def test_payment_before_ex_date_does_not_match(self):
        matched, unmatched, orphan = match_dividends(
            [{"date": "2024-03-20", "quantity": 1, "unitPrice": 1}], [{"date": "2024-03-19", "amount": 1}], 60)
        self.assertEqual((len(matched), len(unmatched), len(orphan)), (0, 1, 1))


if __name__ == "__main__":
    unittest.main()
