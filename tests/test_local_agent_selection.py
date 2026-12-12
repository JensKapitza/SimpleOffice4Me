from __future__ import annotations

import unittest
from urllib.parse import parse_qs

from app import local_system_status


class LocalAgentSelectionTests(unittest.TestCase):
    def test_default_and_explicit_local(self):
        for query in ("", "agent=local", "root=%2Fignored&agent=local"):
            with self.subTest(query=query):
                ids = parse_qs(query, keep_blank_values=True).get("agent", [])
                self.assertTrue(local_system_status.is_local_agent_selection(ids))

    def test_other_or_ambiguous_targets_are_rejected(self):
        for query in ("agent=remote", "agent=", "agent=LOCAL", "agent=local&agent=remote",
                      "agent=remote&agent=local", "agent=local&agent=local",
                      "agent=..%2Fhost", "agent=https%3A%2F%2Fexample.invalid"):
            with self.subTest(query=query):
                ids = parse_qs(query, keep_blank_values=True).get("agent", [])
                self.assertFalse(local_system_status.is_local_agent_selection(ids))
