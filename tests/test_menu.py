"""Exercise real rumps callbacks with dialogs suppressed. Run with a macOS GUI session."""
import sys
import unittest
from unittest.mock import patch

from wordbar.study import Study
from wordbar.plan import Clock


@unittest.skipUnless(sys.platform == "darwin", "requires native Cocoa")
class MenuTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from AppKit import NSApplication, NSApplicationActivationPolicyAccessory
        NSApplication.sharedApplication().setActivationPolicy_(NSApplicationActivationPolicyAccessory)

    def setUp(self):
        from wordbar.app import WordBar, mac
        from rumps import events
        self.s = Study(":memory:")
        self.app = WordBar(self.s)
        self.addCleanup(self.app._quit)
        for event, method in ((events.before_start, self.app.timer.start),
                              (events.before_quit, self.app._quit),
                              (events.on_sleep, self.app._sleep), (events.on_wake, self.app._wake)):
            self.addCleanup(event.unregister, method)
        mock = patch.object(mac, "alert", return_value=0)
        self.alert = mock.start()
        self.addCleanup(mock.stop)
        self.app.welcome = False
        self.t = 0
        self.app.clock = self.app.listener.clock = Clock(lambda: self.t)
        self.click("sample")

    def click(self, key):
        item = self.app.items[key]
        item.callback(item)
        self.assertFalse(any(c.args[0] == "操作未完成" for c in self.alert.call_args_list))

    def test_timed_title_and_menu(self):
        self.assertEqual(self.app.title, "reluctant")
        self.click("displayreveal")
        self.assertFalse(self.app.items["reveal"].hidden)
        self.t = 40
        self.app._tick(None)
        self.assertIn("不情愿的", self.app.title)
        self.app.listener.menuWillOpen_(None)
        self.t += 100
        self.app._tick(None)
        self.assertEqual(self.s.current, "reluctant")
        self.app.listener.menuDidClose_(None)
        self.t += 20
        self.app._tick(None)
        self.assertEqual(self.app.title, "abandon")

    def test_commands(self):
        self.click("done")
        self.assertEqual(self.app.title, "abandon")
        self.click("undo")
        self.assertEqual(self.app.title, "reluctant")
        self.click("pin")
        self.t += 120
        self.app._tick(None)
        self.assertEqual(self.s.current, "reluctant")
        self.click("pin")
        self.click("pause")
        self.app._sleep()
        self.app._wake()
        self.assertIn("paused", self.app.clock.holds)
        self.click("pause")
        self.click("modedaily")
        self.assertFalse(self.app.items["daily"].hidden)
        self.click("stats")
        self.click("miss")
        self.assertEqual(self.s.cards["reluctant"].state, "miss")
