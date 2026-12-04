"""Fixtures for pallet splits, unit boundaries and lineage traversal."""
from datetime import datetime, timezone
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
import sys
import unittest

spec = spec_from_file_location("lot_mass_balance_rules", Path(__file__).resolve().parents[1] / "app/library/lot_mass_balance.py")
core = module_from_spec(spec)
sys.modules[spec.name] = core
spec.loader.exec_module(core)


class LotMassBalanceTests(unittest.TestCase):
    def test_handling_variance_uses_exact_grams_and_keeps_provisional_mass_separate(self):
        received = core.Mass(100_000, "weighed", "receipt")
        retained = core.Mass(60_000, "weighed", "retained")
        for weight, accepted in ((40_000, True), (36_000, True), (35_999, False), (45_000, False)):
            with self.subTest(weight=weight):
                handoff = core.Mass(weight, "weighed", "departure")
                result = core.handling_variance(received, (retained, handoff))
                self.assertEqual(40_000 - weight, result.difference_grams)
                self.assertIs(accepted, result.within_tolerance)
        remainder = core.Mass(40_000, "calculated", "remainder", ("retained", "receipt"), "residual")
        self.assertIsNone(core.handling_variance(received, (retained, remainder)).within_tolerance)
        self.assertIsNone(core.handling_variance(received, ()).difference_grams)

    def split(self, *outputs, source="weighed", tol=400):
        return core.reconcile_split(
            "pallet", core.Mass(100_000, source, "receipt-1"), outputs,
            actor="warehouse-test", at=datetime(2026, 11, 30, 18, tzinfo=timezone.utc), tolerance_basis_points=tol,
        )

    def test_short_delivery_is_separate_from_later_stock_loss(self):
        ordered = core.Mass(100_000, "entered", "purchase-quantity")
        delivery = core.Mass(92_000, "weighed", "receiving-scale")
        result = core.receipt_variance(ordered, delivery)
        self.assertEqual((8_000, False), (result.difference_grams, result.within_tolerance))
        self.assertIsNone(core.receipt_variance(ordered, None).within_tolerance)
        reported = core.Mass(99_000, "estimated", "unweighed")
        self.assertIsNone(core.receipt_variance(ordered, reported).within_tolerance)
        split = core.reconcile_split(
            "pallet", delivery, (("remaining", core.Mass(92_000, "weighed", "internal-scale")),),
            actor="warehouse-test", at=datetime(2026, 11, 30, 18, tzinfo=timezone.utc),
        )
        self.assertTrue(split.within_tolerance)

    def test_exactly_one_residual_is_provisional_and_identifiable(self):
        result = self.split(("scrap", core.Mass(60_000, "weighed", "scale-1")), ("other", None))
        mass = dict(result.outputs)["other"]
        self.assertEqual((40_000, "calculated", ("receipt-1", "scale-1")), (mass.grams, mass.provenance, mass.inputs))
        self.assertEqual("calculated_pending_measurement", result.status)
        self.assertIsNone(result.within_tolerance)
        self.assertEqual("warehouse-test", result.calculation_actor)

    def test_multiple_unknowns_and_estimates_do_not_generate_remainders(self):
        self.assertEqual("incomplete", self.split(("A", None), ("B", None)).status)
        result = self.split(("A", core.Mass(60_000, "estimated", "guess")), ("B", None))
        self.assertIsNone(dict(result.outputs)["B"])
        self.assertEqual("incomplete", result.status)

    def test_tolerance_is_inclusive_and_surplus_is_also_a_difference(self):
        for grams, want in ((96_000, True), (95_999, False), (104_000, True), (104_001, False)):
            with self.subTest(grams=grams):
                output = self.split(("A", core.Mass(grams, "weighed", "scale-1")))
                self.assertEqual(want, output.within_tolerance)
                self.assertEqual(100_000 - grams, output.difference_grams)

    def test_calculated_mass_cannot_certify_measurement(self):
        candidate = self.split(("A", core.Mass(60_000, "weighed", "scale-1")), ("B", None))
        checked = self.split(*candidate.outputs)
        self.assertEqual("provisional", checked.status)
        self.assertIsNone(checked.within_tolerance)

    def test_units_do_not_round_or_treat_pieces_as_mass(self):
        self.assertEqual(40_001, core.net_grams("40,001", "kg"))
        self.assertEqual(42, core.net_grams("42.0", "g"))
        for token, unit in (("20", "pcs"), ("40.1", "g"), ("NaN", "kg"), ("1e3", "g")):
            with self.subTest(token=token), self.assertRaises(ValueError):
                core.net_grams(token, unit)

    def test_duplicate_lots_and_observations_are_rejected(self):
        item = core.Mass(30_000, "weighed", "scale-1")
        with self.assertRaises(ValueError):
            self.split(("A", item), ("A", None))
        with self.assertRaises(ValueError):
            self.split(("A", item), ("B", item))

    def test_recall_from_exact_lots_in_both_directions(self):
        edges = [("pallet", "box"), ("box", "mainboard"), ("mainboard", "ram"), ("box", "scrap"), ("other-pallet", "other-ram")]
        self.assertEqual(("box", "mainboard", "pallet"), core.related_lots(edges, "ram", upstream=True))
        self.assertEqual(("box", "mainboard", "ram", "scrap"), core.related_lots(edges, "pallet"))
