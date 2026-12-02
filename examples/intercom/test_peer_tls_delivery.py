"""Private acceptance fixture, not device firmware or network configuration.

OpenSSL TLS 1.3 runs with synthetic certificates in memory. Routes forward TLS
records without keys. A list stands in for the audible output at one floor.
"""
from contextlib import ExitStack
import hashlib
from pathlib import Path
import socket
import ssl
import subprocess
import tempfile
import unittest

from device_event_codec import DeviceOutbox, decode_press, encode_ack
from floor_access import ButtonBinding, Scope
from ring_ledger import RingLedger
from test_outbox_delivery import FixtureDisk


def openssl(*command):
    subprocess.run(["openssl", *command], check=True, capture_output=True, timeout=15)


class EndpointFixtures:
    def __init__(self, path):
        ca_cert, ca_key = path / "ca.pem", path / "ca.key"
        openssl("req", "-new", "-x509", "-newkey", "ec",
                "-pkeyopt", "ec_paramgen_curve:prime256v1", "-nodes", "-days", "1",
                "-subj", "/CN=Intercom fixture only",
                "-addext", "basicConstraints=critical,CA:TRUE,pathlen:0",
                "-addext", "keyUsage=critical,keyCertSign,cRLSign",
                "-addext", "subjectKeyIdentifier=hash", "-out", ca_cert, "-keyout", ca_key)
        self.ca, self.pairs = ca_cert, {}
        for n, label in enumerate(("door", "floor", "relay", "other"), 1):
            cert, key, csr = (path / f"{label}.{ext}" for ext in ("pem", "key", "csr"))
            openssl("req", "-new", "-newkey", "ec",
                    "-pkeyopt", "ec_paramgen_curve:prime256v1", "-nodes",
                    "-subj", f"/CN={label}", "-keyout", key, "-out", csr)
            extensions = path / f"{label}.cnf"
            extensions.write_text(
                "basicConstraints=critical,CA:FALSE\n"
                "keyUsage=critical,digitalSignature\n"
                "extendedKeyUsage=serverAuth,clientAuth\n"
                "subjectKeyIdentifier=hash\n"
                "authorityKeyIdentifier=keyid:always\n"
                f"subjectAltName=DNS:{label}\n",
                encoding="ascii",
            )
            openssl("x509", "-req", "-in", csr, "-CA", ca_cert, "-CAkey", ca_key,
                    "-extfile", extensions,
                    "-set_serial", str(n), "-days", "1", "-out", cert)
            self.pairs[label] = cert, key

    def context(self, label, server):
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER if server else ssl.PROTOCOL_TLS_CLIENT)
        if not server:
            # The exact certificate is pinned below, before any application I/O.
            ctx.check_hostname = False
        ctx.minimum_version = ssl.TLSVersion.TLSv1_3
        ctx.verify_flags |= ssl.VERIFY_X509_STRICT
        ctx.verify_mode = ssl.CERT_REQUIRED
        ctx.load_verify_locations(cafile=self.ca)
        ctx.load_cert_chain(*self.pairs[label])
        return ctx

    def authenticates(self, peer, expected):
        cert = self.pairs[expected][0]
        fingerprint = hashlib.sha256(ssl.PEM_cert_to_DER_cert(cert.read_text())).digest()
        return hashlib.sha256(peer.getpeercert(binary_form=True)).digest() == fingerprint


class Link:
    def __init__(self, fixture, client, server, route, transit=None):
        self.route, self.records, self.transit = route, [], transit
        self.endpoints = []
        for label, on_server in ((client, False), (server, True)):
            incoming, outgoing = ssl.MemoryBIO(), ssl.MemoryBIO()
            tls = fixture.context(label, on_server).wrap_bio(incoming, outgoing, server_side=on_server)
            self.endpoints.append((tls, incoming, outgoing))
        pending = set(range(2))
        for _ in range(12):
            for i in sorted(pending):
                try:
                    self.endpoints[i][0].do_handshake()
                    pending.remove(i)
                except ssl.SSLWantReadError:
                    pass
                self.forward(i)
            if not pending:
                break
        if pending or any(tls.version() != "TLSv1.3" for tls, _, _ in self.endpoints):
            raise AssertionError("TLS 1.3 handshake did not finish")
        self.client, self.server = (ep[0] for ep in self.endpoints)

    def forward(self, sender):
        if packet := self.endpoints[sender][2].read():
            self.records.append((self.route, packet))
            data = self.transit.forward(sender, packet) if self.transit else packet
            self.endpoints[1 - sender][1].write(data)

    def send(self, sender, payload):
        if self.endpoints[sender][0].write(payload) != len(payload):
            raise AssertionError("fixture requires a complete short frame")
        self.forward(sender)
        return self.endpoints[1 - sender][0].read(256)


class LoopbackRelay:
    """Two private TCP links. The middle hop has sockets but no TLS credentials."""

    def __init__(self, stack):
        left, self._near = self._pair(stack)
        self._far, right = self._pair(stack)
        self._edges = (left, right)
        self.records = []
        self.cut_before_reply = False

    @staticmethod
    def _pair(stack):
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            listener.listen(1)
            listener.settimeout(2)
            client = stack.enter_context(socket.create_connection(listener.getsockname(), timeout=2))
            server, _ = listener.accept()
            stack.enter_context(server)
            server.settimeout(2)
            return client, server

    @staticmethod
    def _read_exact(channel, size):
        chunks = bytearray()
        while len(chunks) < size:
            part = channel.recv(size - len(chunks))
            if not part:
                raise EOFError("loopback fixture disconnected")
            chunks.extend(part)
        return bytes(chunks)

    def forward(self, sender, packet):
        ingress, egress = (self._near, self._far) if sender == 0 else (self._far, self._near)
        self._edges[sender].sendall(packet)
        received = self._read_exact(ingress, len(packet))
        self.records.append((sender, received))
        if self.cut_before_reply and sender == 1:
            # Close only the return leg after receiving its encrypted record.
            egress.shutdown(socket.SHUT_WR)
        else:
            egress.sendall(received)
        return self._read_exact(self._edges[1 - sender], len(received))


class PairedRelayTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(temp.cleanup)
        cls.endpoints = EndpointFixtures(Path(temp.name))

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name)
        self.db = self.path / "receiver.db"
        self.disk = FixtureDisk(self.path / "sender.db")
        self.disk.initialize()
        self.outbox = DeviceOutbox(self.disk.load, self.disk.replace)
        self.frame = self.outbox.queue("ring")
        self.binding = ButtonBinding("door", Scope("fixture", "floor"), ("entry",), "entry", 1)
        self.audible = []

    def deliver(self, link, now, lose_receipt=False):
        if not self.endpoints.authenticates(link.client, "floor"):
            return None
        if not self.endpoints.authenticates(link.server, "door"):
            return None
        counter, local_input = decode_press(link.send(0, self.frame))
        if local_input != self.binding.local_input:
            return None
        receipt = RingLedger(self.db).accept(self.binding, "door", counter, now)
        if receipt is None:
            return None
        if receipt.created:
            self.audible.append(receipt.event)
        reply = encode_ack(counter, receipt.event)
        if lose_receipt:
            self.assertEqual(len(reply), link.server.write(reply))
            encrypted_receipt = link.endpoints[1][2].read()
            self.assertTrue(encrypted_receipt)
            self.assertNotIn(reply, encrypted_receipt)
            # Drop the emitted TLS application record before the door receives it.
        else:
            self.assertEqual(receipt.event, self.outbox.acknowledge(link.send(1, reply)))
        return reply

    def test_receipt_lost_then_retry_same_frame_direct_after_receiver_restart(self):
        via_relay = Link(self.endpoints, "door", "floor", "relay")
        original = self.deliver(via_relay, 100, lose_receipt=True)
        self.assertIsNotNone(original)
        self.assertEqual(self.frame, self.outbox.pending())
        self.outbox = DeviceOutbox(self.disk.load, self.disk.replace)
        direct = Link(self.endpoints, "door", "floor", "direct")
        self.assertEqual(original, self.deliver(direct, 101))
        self.assertIsNone(self.outbox.pending())
        self.assertEqual(1, len(self.audible))
        for link in (via_relay, direct):
            records = b"".join(packet for _, packet in link.records)
            self.assertNotIn(self.frame, records)
            self.assertNotIn(original, records)

    def test_real_tcp_return_path_break_does_not_repeat_the_ring_on_another_path(self):
        with ExitStack() as stack:
            hop = LoopbackRelay(stack)
            link = Link(self.endpoints, "door", "floor", "existing station", transit=hop)
            hop.cut_before_reply = True
            with self.assertRaisesRegex(EOFError, "loopback fixture disconnected"):
                self.deliver(link, 100)
            self.assertEqual(self.frame, self.outbox.pending())
            self.assertEqual(1, len(self.audible))
            first_ring = self.audible[0]

        self.outbox = DeviceOutbox(self.disk.load, self.disk.replace)
        with ExitStack() as stack:
            replacement = LoopbackRelay(stack)
            link = Link(self.endpoints, "door", "floor", "replacement path", transit=replacement)
            self.assertEqual(encode_ack(1, first_ring), self.deliver(link, 101))
        self.assertIsNone(self.outbox.pending())
        self.assertEqual([first_ring], self.audible)

    def test_paired_devices_ring_across_real_loopback_tcp_hop_without_master(self):
        # The device trust fixtures stand in for previous enrollment. There is
        # deliberately no running Master in the topology below.
        with ExitStack() as stack:
            hop = LoopbackRelay(stack)
            link = Link(self.endpoints, "door", "floor", "existing station", transit=hop)
            receipt = self.deliver(link, 100)
            self.assertIsNotNone(receipt)
            self.assertIsNone(self.outbox.pending())
            self.assertEqual(1, len(self.audible))
            self.assertEqual({0, 1}, {direction for direction, _ in hop.records})
            through_middle = b"".join(packet for _, packet in hop.records)
            self.assertNotIn(self.frame, through_middle)
            self.assertNotIn(receipt, through_middle)

    def test_relay_ack_and_unpaired_client_have_no_authority(self):
        relay = Link(self.endpoints, "door", "relay", "relay-as-endpoint")
        # A well-formed response from a recognised CA is not proof of floor identity.
        candidate = relay.send(1, encode_ack(1, "a" * 32))
        if self.endpoints.authenticates(relay.client, "floor"):
            self.outbox.acknowledge(candidate)
        self.assertEqual(self.frame, self.outbox.pending())
        other = Link(self.endpoints, "other", "floor", "direct")
        self.assertIsNone(self.deliver(other, 100))
        self.assertFalse(self.db.exists())
        self.assertFalse(self.audible)
        self.assertEqual(self.frame, self.outbox.pending())


if __name__ == "__main__":
    unittest.main()
