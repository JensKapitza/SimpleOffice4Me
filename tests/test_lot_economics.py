"""Offline regression fixtures for the internal lot economics read model."""
import sys
import unittest
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path

SPEC = spec_from_file_location("simpleoffice_lot_economics", Path(__file__).resolve().parents[1] / "app" / "lot_economics.py")
MODEL = module_from_spec(SPEC)
sys.modules[SPEC.name] = MODEL
SPEC.loader.exec_module(MODEL)
Booking, BookedWork, Component = MODEL.Booking, MODEL.BookedWork, MODEL.Component
Eur, Scenario = MODEL.Eur, MODEL.Scenario


def entry(booking_id, component, cents):
    return Booking(booking_id=booking_id, component=component, amount=Eur(cents) if cents is not None else None)


class LotEconomicsTests(unittest.TestCase):
    def test_invoice_date_range_includes_both_days_and_rejects_invalid_values(self):
        bounds = MODEL.invoice_date_range("2026-11-01", "2026-11-30")
        for day in ("2026-11-01", "2026-11-30"):
            self.assertTrue(MODEL.invoice_date_in_range(day, bounds))
        for day in ("2026-10-31", "2026-12-01", "2026-11-31", ""):
            self.assertFalse(MODEL.invoice_date_in_range(day, bounds))
        self.assertTrue(MODEL.invoice_date_in_range("2026-10-01", MODEL.invoice_date_range("", "2026-11-30")))
        self.assertTrue(MODEL.invoice_date_in_range("2026-12-01", MODEL.invoice_date_range("2026-11-30", "")))
        for start, end in (("2026-11-30", "2026-11-01"), ("2026-11-31", ""), ("", "20261130")):
            with self.subTest(start=start, end=end), self.assertRaises(ValueError):
                MODEL.invoice_date_range(start, end)

    def test_recipient_filter_reaches_rows_outside_default_limit(self):
        rows = [(f"fixture-{i:02}", f"Käufer {i:02}", [Eur(i), None]) for i in range(53)]
        self.assertEqual(MODEL.filter_invoice_recipients(rows, ""), (rows[:50], True))
        self.assertEqual(MODEL.filter_invoice_recipients(rows, "KÄUFER 52"), (rows[-1:], False))
        self.assertEqual(MODEL.filter_invoice_recipients(rows, "FIXTURE-52"), (rows[-1:], False))
        self.assertEqual(MODEL.filter_invoice_recipients(rows, "fixture-5"), ([], False))


    def test_invoice_recipient_comparison_preserves_distinct_ids_and_missing_columns(self):
        result = MODEL.invoice_comparison_by_recipient([
            [("a", "Common", Eur(12000)), ("a", "Common", Eur(1000)), ("b", "Common", Eur(6000))],
            [("a", "Common", Eur(4500)), ("a", "Historical", Eur(0))],
        ])
        self.assertEqual([
            ("a", "Common", [Eur(13000), Eur(4500)]),
            ("b", "Common", [Eur(6000), None]),
            ("a", "Historical", [None, Eur(0)]),
        ], result)

    def test_optional_combination_uses_contact_id_and_preserves_known_zero(self):
        rows = MODEL.invoice_comparison_by_recipient([
            [("a", "Common", Eur(130)), ("a", "Earlier", Eur(12)), ("b", "Common", Eur(600))],
            [("a", "Earlier", Eur(0))],
        ])
        combined = MODEL.combine_recipient_aliases(rows)
        self.assertEqual([
            ("b", "Common", [Eur(600), None]),
            ("a", "Common / Earlier", [Eur(142), Eur(0)]),
        ], combined)
        self.assertEqual((combined[1:], False), MODEL.filter_invoice_recipients(combined, "earlier"))

    def test_recycler_subtotal_is_separate_and_requires_all_three_evidence_amounts(self):
        net = MODEL.recycler_evidence_subtotal
        self.assertEqual(net(Eur(8500), Eur(5000), Eur(3000)), Eur(500))
        self.assertEqual(net(Eur(8000), Eur(5000), Eur(3000)), Eur(0))
        self.assertEqual(net(Eur(7900), Eur(5000), Eur(3000)), Eur(-100))
        self.assertIsNone(net(None, Eur(5000), Eur(3000)))
        self.assertIsNone(net(Eur(8500), None, Eur(3000)))
        self.assertIsNone(net(Eur(8500), Eur(5000), None))

    def test_recycler_evidence_states_do_not_confuse_missing_or_review_with_zero(self):
        state = MODEL.evidence_state
        self.assertEqual("missing", state(None, needs_review=False))
        self.assertEqual("review", state(None, needs_review=True))
        self.assertEqual("review", state(Eur(123), needs_review=True))
        self.assertEqual("confirmed", state(Eur(0), needs_review=False))

    def test_confirmed_net_credits_and_snapshot_labor_are_separate(self):
        report = MODEL.historical_margin(
            [
                entry("invoice:1", Component.REVENUE, 36000),
                entry("recycler:1", Component.REVENUE, 4000),
                entry("credit:1", Component.CREDIT, 2500),
                entry("shipping:1", Component.DIRECT, 1500),
                entry("purchase:1", Component.PROCUREMENT, 15000),
                entry("overhead:1", Component.OVERHEAD, 1000),
                Booking(booking_id="time:1", component=Component.LABOR, work=BookedWork(90, Eur(3000))),
                Booking(booking_id="time:2", component=Component.LABOR, work=BookedWork(30, Eur(4200))),
            ],
            sources_complete=True,
        )
        self.assertEqual(Eur(37500), report.known_net_revenue)
        self.assertEqual(Eur(6600), report.labor)
        self.assertEqual(Eur(13400), report.margin)

    def test_zero_missing_and_unattested_sources_are_not_conflated(self):
        items = [entry("invoice:1", Component.REVENUE, 10000), entry("shipping:1", Component.DIRECT, 0)]
        self.assertEqual(Eur(10000), MODEL.historical_margin(items, sources_complete=True).margin)
        self.assertIsNone(MODEL.historical_margin(items, sources_complete=False).margin)
        items.extend([
            entry("purchase:1", Component.PROCUREMENT, None),
            Booking(booking_id="time:1", component=Component.LABOR, work=BookedWork(30, None)),
        ])
        result = MODEL.historical_margin(items, sources_complete=True)
        self.assertEqual(("purchase:1", "time:1"), result.missing_booking_ids)
        self.assertEqual(Eur(10000), result.known_subtotal)
        self.assertIsNone(result.margin)
        self.assertIsNone(BookedWork(None, Eur(3000)).cost())

    def test_double_counting_is_rejected(self):
        booking = entry("invoice:1", Component.REVENUE, 6500)
        with self.assertRaisesRegex(ValueError, "Duplicate"):
            MODEL.historical_margin([booking, booking], sources_complete=True)

    def test_labor_rounds_half_up_exactly_per_booking(self):
        self.assertEqual(Eur(1), BookedWork(1, Eur(30)).cost())
        self.assertEqual(Eur(0), BookedWork(1, Eur(29)).cost())
        self.assertEqual(Eur(617), BookedWork(15, Eur(2468)).cost())
        with self.assertRaises(TypeError):
            Eur(1.0)
        with self.assertRaises(ValueError):
            BookedWork(True, Eur(20))
        with self.assertRaises(ValueError):
            entry("invalid", Component.CREDIT, -2)

    def test_plan_b_ignores_historical_sunk_cost_and_fails_closed_on_missing_inputs(self):
        sort = Scenario(label="Sortieren", future_revenue=Eur(22000), future_credits=Eur(0),
                        avoidable_costs=Eur(5000), future_work=BookedWork(180, Eur(4000)))
        scrap = Scenario(label="Direktverwertung", future_revenue=Eur(10000), future_credits=Eur(0),
                         avoidable_costs=Eur(1000), future_work=BookedWork(30, Eur(4000)))
        first = MODEL.compare_scenarios(sort, scrap, shared_sunk_cost=Eur(16000))
        second = MODEL.compare_scenarios(sort, scrap, shared_sunk_cost=Eur(18000))
        self.assertEqual(Eur(5000), first.current_contribution)
        self.assertEqual(Eur(7000), first.alternative_contribution)
        self.assertEqual(Eur(2000), first.alternative_difference)
        self.assertEqual(first.alternative_difference, second.alternative_difference)
        self.assertEqual(Eur(16000), first.shared_sunk_cost_excluded)
        unknown = Scenario(label="Offen", future_revenue=Eur(10000), future_credits=Eur(0),
                           avoidable_costs=None, future_work=BookedWork(30, Eur(4000)))
        self.assertIsNone(MODEL.compare_scenarios(sort, unknown, shared_sunk_cost=None).alternative_difference)

    def test_plan_b_time_limit_is_the_last_whole_minute_at_the_current_rate(self):
        def scenario(value, minutes, rate):
            return Scenario(label="Plan", future_revenue=Eur(value), future_credits=Eur(0),
                            avoidable_costs=Eur(0), future_work=BookedWork(minutes, rate))

        plan_b = scenario(3500, 0, None)
        current = scenario(6500, None, Eur(3000))
        result = MODEL.compare_scenarios(current, plan_b, shared_sunk_cost=Eur(123))
        self.assertIsNone(result.current_contribution)
        self.assertEqual(MODEL.WorkLimit(MODEL.WorkLimitState.BOUNDED, 60, True), result.current_work_limit)
        self.assertEqual(result.current_work_limit,
                         MODEL.compare_scenarios(current, plan_b, shared_sunk_cost=Eur(900000)).current_work_limit)
        for minutes, expected in ((59, -50), (60, 0), (61, 50)):
            comparison = MODEL.compare_scenarios(scenario(6500, minutes, Eur(3000)), plan_b, shared_sunk_cost=None)
            self.assertEqual(Eur(expected), comparison.alternative_difference)
        shift = MODEL.compare_scenarios(scenario(6500, 0, Eur(3001)), plan_b, shared_sunk_cost=None)
        self.assertEqual(MODEL.WorkLimit(MODEL.WorkLimitState.BOUNDED, 59, False), shift.current_work_limit)
        slow_rate = MODEL.compare_scenarios(scenario(3500, 0, Eur(1)), plan_b, shared_sunk_cost=None)
        self.assertEqual(MODEL.WorkLimit(MODEL.WorkLimitState.BOUNDED, 29, True), slow_rate.current_work_limit)
        self.assertEqual(Eur(1), scenario(3500, 30, Eur(1)).future_work.cost())

    def test_plan_b_distinguishes_empty_rate_free_time_and_a_losing_route(self):
        def scenario(revenue, minutes, rate):
            return Scenario(label="Plan", future_revenue=revenue, future_credits=Eur(0),
                            avoidable_costs=Eur(0), future_work=BookedWork(minutes, rate))

        plan_b = scenario(Eur(3500), 0, None)
        cases = (
            (scenario(Eur(6500), 0, None), plan_b, MODEL.WorkLimitState.UNKNOWN, False),
            (scenario(Eur(6500), 15, Eur(0)), plan_b, MODEL.WorkLimitState.TIME_INDEPENDENT, False),
            (scenario(Eur(3500), 15, Eur(0)), plan_b, MODEL.WorkLimitState.TIME_INDEPENDENT, True),
            (scenario(Eur(3499), None, None), plan_b, MODEL.WorkLimitState.ALTERNATIVE_AHEAD, False),
            (scenario(Eur(3499), 15, Eur(0)), plan_b, MODEL.WorkLimitState.ALTERNATIVE_AHEAD, False),
            (scenario(Eur(6500), 0, Eur(3000)), scenario(Eur(3500), None, Eur(0)), MODEL.WorkLimitState.UNKNOWN, False),
            (scenario(None, 0, Eur(3000)), plan_b, MODEL.WorkLimitState.UNKNOWN, False),
        )
        for current, alternative, state, tie in cases:
            with self.subTest(state=state, current=current, alternative=alternative):
                result = MODEL.compare_scenarios(current, alternative, shared_sunk_cost=None)
                self.assertEqual(MODEL.WorkLimit(state, None, tie), result.current_work_limit)
        self.assertEqual(Eur(6500), scenario(Eur(6500), 0, None).contribution())


if __name__ == "__main__":
    unittest.main()
