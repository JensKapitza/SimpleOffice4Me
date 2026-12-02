"""One authenticated board, two physical-input claims, independently scoped calls."""
from dataclasses import replace
from pathlib import Path

from device_event_codec import decode_ack
from floor_access import live_view
from multi_input_queue import InputQueue, QueueBusy
from test_intercom_http import LocalFixture
from test_outbox_delivery import FrameFixture, framed_ring


class TwoButtonFixture(LocalFixture):
    def __init__(self, ledger, subjects, bindings):
        super().__init__(ledger, subjects, bindings)
        first = replace(bindings["door1"], local_input="button-a")
        second = replace(bindings["door2"], device="door1", local_input="button-b")
        self.inputs = {("door1", first.local_input): first, ("door1", second.local_input): second}

    def binding_for_input(self, device, local_input):
        return self.inputs.get((device, local_input))

    def active(self, viewer, ring, camera=None):
        binding = self.binding_for_input(ring.button.device, ring.button.local_input)
        return live_view(viewer, ring, binding, self.now, camera) if binding else ()

    def ring(self, env, device):
        return framed_ring(self, env, device)


class TwoButtonsTest(FrameFixture):
    fixture_class = TwoButtonFixture

    def test_simultaneous_inputs_distinct_destinations_and_lost_ack(self):
        path = Path(self.app.ledger.path).with_name("two-buttons.sqlite")
        q = InputQueue(path, capacity=2)
        q.initialize()
        fixture_generation = "a" * 32  # Valid generation stored; separate test covers expiry.
        q.queue("button-a", fixture_generation)
        _, frame_a, _ = q.pending()
        self.assertEqual(201, self.send_frame("ring1", frame_a)[0])  # Receipt intentionally lost.
        q.queue("button-b", fixture_generation)
        with self.assertRaises(QueueBusy):
            q.queue("button-a", fixture_generation)

        resumed = InputQueue(path, capacity=2)
        self.assertEqual(frame_a, resumed.pending()[1])
        self.assertEqual(409, self.send_frame("ring1", b"SO1 1 button-b\n")[0])
        self.assertEqual(404, self.send_frame("ring2", frame_a)[0])
        receipts = [self.send_frame("ring1", frame_a) for _ in range(2)]
        self.assertEqual(receipts[0], receipts[1])
        status, body = receipts[0]
        self.assertEqual(200, status)
        first = resumed.acknowledge(body["receipt"].encode("ascii"))

        _, frame_b, _ = resumed.pending()
        self.assertEqual(b"SO1 2 button-b\n", frame_b)
        status, body = self.send_frame("ring1", frame_b)
        self.assertEqual(201, status)
        second = resumed.acknowledge(body["receipt"].encode("ascii"))
        self.assertNotEqual(first, second)
        self.assertEqual(second, decode_ack(self.send_frame("ring1", frame_b)[1]["receipt"].encode("ascii"), 2))
        self.assertEqual((200, {"calls": [first]}), self.request("floor1-up", "/calls"))
        self.assertEqual((200, {"calls": [second]}), self.request("floor2", "/calls"))
        self.assertEqual((200, {"calls": []}), self.request("admin", "/calls"))
        self.assertEqual(404, self.request("floor1-up", "/calls/" + second)[0])
        self.assertEqual(404, self.request("floor2", "/calls/" + first)[0])
        self.assertIsNone(resumed.pending())
