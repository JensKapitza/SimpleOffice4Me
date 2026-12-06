"""Private acceptance model for station replacement, not a provisioning service."""
from dataclasses import dataclass
import hashlib
from pathlib import Path
import shutil
import ssl
import tempfile
import unittest

from button_pairing import MasterPairing, Station
from test_peer_tls_delivery import EndpointFixtures, Link


@dataclass(frozen=True)
class TrustSnapshot:
    revision: int
    slot: Station
    expected_device: str


class PeerTrustFixture:
    def __init__(self, snapshot):
        self.current = snapshot

    def apply_from_authority(self, incoming):
        """Fixture input stands for an already authenticated policy update."""
        if incoming.slot != self.current.slot or incoming.revision <= self.current.revision:
            return False
        self.current = incoming
        return True

    def accepts(self, endpoints, label):
        link = Link(endpoints, label, "floor", "existing station")
        return endpoints.authenticates(link.server, self.current.expected_device)


class StationReplacementTest(unittest.TestCase):
    def test_explicit_replacement_preserves_slot_and_updated_peer_rejects_old_device(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        endpoints = EndpointFixtures(root)
        template = root / "plan.json"
        template.write_text('{"schema":1,"station_id":"entrance","scanner":"none"}\n')
        copies, pins = [], {}
        for label in ("door", "other"):
            directory = root / label
            directory.mkdir()
            copies.append(Path(shutil.copyfile(template, directory / "plan.json")))
            cert = endpoints.pairs[label][0]
            pins[label] = hashlib.sha256(ssl.PEM_cert_to_DER_cert(cert.read_text())).hexdigest()
        self.assertEqual(copies[0].read_bytes(), copies[1].read_bytes())
        self.assertNotEqual(pins["door"], pins["other"])

        # Even two prepared certificates cannot silently claim one occupied slot.
        slot = Station("Entrance", "ground", "ring-button")
        master = MasterPairing(root / "registry.db", {pin: slot for pin in pins.values()})
        master.connect_edge(True)
        self.assertEqual(slot, master.accept(pins["door"]))
        master.connect_edge(False)
        master.connect_edge(True)
        self.assertIsNone(master.accept(pins["other"]))

        original = TrustSnapshot(1, slot, "door")
        replacement = TrustSnapshot(2, slot, "other")
        updated, offline = (PeerTrustFixture(original) for _ in range(2))
        historical_event = (original.slot, "event-001")
        self.assertTrue(updated.apply_from_authority(replacement))
        self.assertFalse(updated.apply_from_authority(original))
        self.assertFalse(updated.accepts(endpoints, "door"))
        self.assertTrue(updated.accepts(endpoints, "other"))
        # No claim of instant revocation if the update cannot reach the peer.
        self.assertTrue(offline.accepts(endpoints, "door"))
        self.assertFalse(offline.accepts(endpoints, "other"))
        self.assertNotEqual(offline.current.revision, updated.current.revision)
        self.assertTrue(offline.apply_from_authority(replacement))
        self.assertFalse(offline.accepts(endpoints, "door"))
        self.assertTrue(offline.accepts(endpoints, "other"))
        self.assertEqual(historical_event, (updated.current.slot, "event-001"))
