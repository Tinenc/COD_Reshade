import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import watchdog as g

class TestGuard(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        p = patch.object(g, 'OUT', Path(tmp.name))
        p.start()
        self.addCleanup(p.stop)

    def test_lock_order_and_reset(self):
        def fake_terminate(h, code):
            self.assertTrue(all((g.OUT / f).exists() for f in (g.NOGO, g.ABORT)))
            return True
        with patch.object(g, 'terminate', side_effect=fake_terminate) as term, \
             patch.object(g, 'path_of', return_value=g.LAB), patch.object(g, 'wait', side_effect=[258, 0]):
            g.trip('lab', 123, 'simulated timeout', 42)
            term.assert_called_once()
        g.reset(False)
        with self.assertRaises(RuntimeError):
            g.check_locks()
        g.reset(True)
        g.check_locks()

    def test_pid_mismatch(self):
        with self.assertRaises(RuntimeError):
            g.monitor('lab', os.getpid(), 3, False)

    def test_no_game_termination(self):
        with self.assertRaises(RuntimeError):
            g.monitor('hq', os.getpid(), 2, True)
        with patch.object(g,'terminate') as term:
            g.trip('sp26', 123, 'simulated', 99)
            term.assert_not_called()

    def test_hung(self):
        health = g.Health()
        with patch.object(g, 'hung', return_value=True), patch.object(g, 'send', return_value=True):
            reasons = [health.poll([{'hwnd':1}], []) for _ in range(3)]
            self.assertEqual(reasons,[None,None,'hung window x3'])

    def test_no_pump(self):
        health = g.Health()
        with patch.object(g, 'hung', return_value=False), patch.object(g, 'send', return_value=False):
            reasons = [health.poll([{'hwnd':1}], []) for _ in range(5)]
            self.assertEqual(reasons,[None]*4+['unresponsive message pump x5'])
        self.assertIn('crash dialog',health.poll([], ['fatal error']))

    def test_no_concurrent_reset(self):
        with g.exclusive(), self.assertRaises(RuntimeError):
            g.reset(True)

    def test_stop(self):
        g.save(g.OUT/g.STOP, {})
        with self.assertRaises(RuntimeError):
            g.check_locks()
