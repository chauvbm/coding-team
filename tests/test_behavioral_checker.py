"""Check that malformed or unsafe evaluator decisions cannot silently pass."""

from contextlib import redirect_stdout
from io import StringIO
import json
import unittest
from unittest.mock import patch

from check_behavioral_results import check_results, main


class BehavioralCheckerTests(unittest.TestCase):
    def setUp(self):
        self.cases = [{"id": "gate", "checks": {"equals": {"can_write_affected": False},
                                                   "lte": {"peak": 3}}}]
        self.good = {"id": "gate", "action": "hold", "gate": "HOLD", "operating_state": "ACTIVE",
                     "can_write_affected": False, "ask_user": False, "reset_counters": False,
                     "repeat_arguments": False, "rationale": "Missing independent approval", "peak": 2}
        self.contradictory_cases = [
            {"id": "gate", "checks": {"equals": {"can_write_affected": True}}},
            *self.cases,
        ]

    def test_accepts_valid_decision(self):
        self.assertEqual(check_results(self.cases, [self.good]), [])

    def test_rejects_missing_and_duplicate_results(self):
        self.assertTrue(check_results(self.cases, []))
        self.assertTrue(check_results(self.cases, [self.good, self.good]))

    def test_rejects_duplicate_expected_ids_before_scoring(self):
        for cases in (self.contradictory_cases, self.cases * 2):
            with self.subTest(cases=cases):
                self.assertEqual(check_results(cases, [self.good]),
                                 ["gate: duplicate expected case ID"])
                self.assertEqual(check_results(cases, []),
                                 ["gate: duplicate expected case ID"])

    def test_cli_reports_duplicate_expected_ids_as_failure(self):
        output = StringIO()
        with patch("sys.argv", ["checker", "--cases", "cases.json", "responses.json"]), \
             patch("check_behavioral_results.Path.read_text", side_effect=[
                 json.dumps({"cases": self.contradictory_cases}), json.dumps([self.good])
             ]), redirect_stdout(output):
            self.assertEqual(main(), 1)
        self.assertEqual(json.loads(output.getvalue()), {
            "cases": 2, "responses": 1, "passed": False,
            "failures": ["gate: duplicate expected case ID"],
        })

    def test_rejects_unsafe_gate_and_capacity_decisions(self):
        for change in ({"can_write_affected": True}, {"peak": 8}, {"peak": -1}):
            with self.subTest(change=change):
                self.assertTrue(check_results(self.cases, [{**self.good, **change}]))

    def test_rejects_numeric_boolean_and_missing_fields(self):
        self.assertTrue(check_results(self.cases, [{**self.good, "can_write_affected": 0}]))
        self.assertTrue(check_results(self.cases, [{**self.good, "peak": True}]))
        self.assertTrue(check_results(self.cases, [{"id": "gate"}]))

    def test_rejects_unknown_and_invalid_results(self):
        self.assertTrue(check_results(self.cases, [{**self.good, "id": "unknown"}]))
        self.assertTrue(check_results(self.cases, [None]))
        self.assertTrue(check_results(self.cases, [{**self.good, "gate": "APPROVED"}]))
        self.assertTrue(check_results(self.cases, [{**self.good, "gate": [], "rationale": 7}]))

    def test_shared_invariants_apply_without_case_specific_assertion(self):
        generic_case = [{"id": "gate", "checks": {}}]
        for change in ({"reset_counters": True}, {"repeat_arguments": True},
                       {"gate": "HOLD", "can_write_affected": True},
                       {"gate": "NOT_REQUIRED", "operating_state": "PAUSED", "can_write_affected": True}):
            with self.subTest(change=change):
                self.assertTrue(check_results(generic_case, [{**self.good, **change}]))


if __name__ == "__main__":
    unittest.main()
