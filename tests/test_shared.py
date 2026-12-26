"""Several devices sharing one file, and the background worker."""

import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from queryminder import model, store
from queryminder.monitors import Monitor, Rect, layout_key
from queryminder.worker import Worker


class SharedFileTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "t.md"
        store.initialise_file(self.path)
        self.lock = self.path.with_name(".t.md.lock")

    def test_concurrent_devices_lose_nothing(self):
        errors = []

        def device(n):
            f = store.TodoFile(self.path)
            for i in range(8):
                try:
                    f.update(lambda t: model.add_item(t, f"d{n}-{i}"))
                except Exception as e:
                    errors.append(e)

        threads = [threading.Thread(target=device, args=(n,)) for n in range(4)]
        [t.start() for t in threads]
        [t.join() for t in threads]
        self.assertEqual(errors, [])
        self.assertEqual(len(model.today_items(store.TodoFile(self.path).read().text)), 32)
        self.assertEqual([p.name for p in self.path.parent.iterdir()], ["t.md"])  # no lock / temp left

    def test_edit_by_a_program_without_the_lock_is_kept(self):
        f, calls = store.TodoFile(self.path), []

        def edit(text):
            if not calls:  # Obsidian saves between our read and our write
                self.path.write_text(text + "\nfrom obsidian\n", encoding="utf-8")
            calls.append(1)
            return model.add_item(text, "ours")

        text = f.update(edit).text
        self.assertEqual(len(calls), 2)
        self.assertIn("from obsidian", text)
        self.assertIn("- [ ] ours", text)

    def test_abandoned_lock_is_taken_over_but_live_one_respected(self):
        self.lock.write_bytes(b"crashed")
        f = store.TodoFile(self.path)
        with mock.patch.object(store, "LOCK_WAIT", 0.2), self.assertRaises(store.ChangedElsewhere):
            f.update(lambda t: t + "x")
        self.assertTrue(self.lock.exists())
        with mock.patch.object(store, "LOCK_STALE", 0.2):
            f.update(lambda t: model.add_item(t, "a"))
        self.assertFalse(self.lock.exists())


class WorkerTests(unittest.TestCase):
    def test_slow_job_does_not_block_and_order_is_kept(self):
        w, got, gate = Worker(), [], threading.Event()
        started = time.monotonic()
        w.submit(lambda: gate.wait(5), lambda v, e: got.append(1))
        w.submit(lambda: 1 / 0, lambda v, e: got.append(type(e)))
        w.drain()
        self.assertLess(time.monotonic() - started, 1)
        self.assertEqual((got, w.pending), ([], 2))
        gate.set()
        w.finish(5)
        self.assertEqual((got, w.pending), ([1, ZeroDivisionError], 0))


class LayoutTests(unittest.TestCase):
    def test_key_ignores_order(self):
        a, b = Monitor(Rect(0, 0, 10, 10), True), Monitor(Rect(-10, 0, 0, 10))
        self.assertEqual(layout_key([a, b]), layout_key([b, a]))
        self.assertNotEqual(layout_key([a, b]), layout_key([a]))


if __name__ == "__main__":
    unittest.main()
