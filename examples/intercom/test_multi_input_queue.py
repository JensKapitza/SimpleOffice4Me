from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import sqlite3
from contextlib import closing
from tempfile import TemporaryDirectory
import unittest

from device_event_codec import encode_ack
from multi_input_queue import InputQueue, QueueBusy


A = "1" * 32
B = "2" * 32
EVENT = "a" * 32


class MultiInputQueueTest(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "queue.sqlite"
        self.q = InputQueue(self.path, capacity=2)

    def test_on_reopen_second_button_retains_input_number_and_original_generation(self):
        self.q.initialize()
        self.assertEqual(1, self.q.queue("button-a", A))
        self.assertEqual(2, self.q.queue("button-b", A))
        with self.assertRaises(QueueBusy):
            self.q.queue("button-c", A)
        q = InputQueue(self.path, capacity=2)
        self.assertEqual((1, b"SO1 1 button-a\n", A), q.pending())
        with self.assertRaises(ValueError):
            q.acknowledge(encode_ack(2, EVENT))
        q.acknowledge(encode_ack(1, EVENT))
        self.assertEqual((2, b"SO1 2 button-b\n", A), q.pending())
        q.finish_retired(2)
        self.assertIsNone(q.pending())
        self.assertEqual(3, q.queue("button-b", B))
        self.assertEqual((3, b"SO1 3 button-b\n", B), q.pending())

    def test_separate_instances_concurrently_allocate_distinct_numbers(self):
        self.q.initialize()
        with ThreadPoolExecutor(max_workers=2) as pool:
            numbers = list(pool.map(lambda name: InputQueue(self.path).queue(name, A), ["button-a", "button-b"]))
        self.assertEqual({1, 2}, set(numbers))
        names_by_counter = dict(zip(numbers, ("button-a", "button-b"), strict=True))
        for number in (1, 2):
            self.assertEqual((number, ("SO1 %d %s\n" % (number, names_by_counter[number])).encode(), A),
                             self.q.pending())
            self.q.acknowledge(encode_ack(number, EVENT))

    def test_missing_database_does_not_initialize_and_reenrollment_cannot_erase_state(self):
        with self.assertRaises(sqlite3.OperationalError):
            self.q.pending()
        self.assertFalse(self.path.exists())
        self.q.initialize()
        self.q.queue("button-a", A)
        with self.assertRaises(sqlite3.OperationalError):
            self.q.initialize()
        self.assertEqual((1, b"SO1 1 button-a\n", A), self.q.pending())

    def test_inconsistent_record_fails_without_sending_or_consuming_counter(self):
        self.q.initialize()
        with self.assertRaises(ValueError):
            self.q.queue("button-a", "not-a-generation")
        self.assertEqual(1, self.q.queue("button-a", A))
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("UPDATE pending SET frame=?", (b"SO1 2 button-a\n",))
        with self.assertRaises(ValueError):
            self.q.pending()
        with self.assertRaises(ValueError):
            self.q.acknowledge(encode_ack(1, EVENT))
        with closing(sqlite3.connect(self.path)) as db:
            self.assertEqual(1, db.execute("SELECT count(*) FROM pending").fetchone()[0])


if __name__ == "__main__":
    unittest.main()
