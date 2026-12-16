"""Exercise real rumps callbacks with dialogs suppressed. Run with a macOS GUI session."""
from concurrent.futures import Future
import sys
import unittest
from unittest.mock import Mock, patch

from wordbar.study import Study
from wordbar.plan import Clock, RELATED_LIMITS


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
        # Control when the index becomes available without scanning the real
        # dictionary once per test.
        self.app.index_job = Future()
        self.addCleanup(self.app.lexicon.db.close)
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

    def visible_menu(self):
        return [getattr(item, "title", None) for item in self.app.menu.values()
                if not item._menuitem.isHidden()]

    def test_compact_menu(self):
        import rumps
        from wordbar.app import mac
        top = self.visible_menu()
        self.assertEqual(top, ["🟢  已掌握", "📖  在字典中查看", None, "词卡", None, "more"])
        self.assertIsNone(self.app.quit_button)
        with patch.object(mac, "open_dictionary") as lookup:
            self.click("lookup")
            lookup.assert_called_once_with("reluctant")

        items = self.app.items
        more = list(items["more"].values())
        self.assertEqual(more[-1].title, "退出 WordBar")
        self.assertIs(more[-1].callback, rumps.quit_application)
        for key in ("speak", "miss", "known", "undo", "prev", "next", "pin", "pause",
                    "display", "interval", "reveal", "zh_limit", "related_limits", "progress", "order", "mode",
                    "spaced", "active", "new_limit", "review_limit", "reset_hour", "keep_going",
                    "auto_speak", "accent", "login", "summary", "stats", "import", "books"):
            self.assertTrue(any(item is items[key] for item in more), key)

    def test_related_menu(self):
        from wordbar.app import mac
        index = Mock()
        index.match.return_value = (["effect"], [], ["flower"], ["invoked", "invoking"], ["evoke"])
        self.app.listener.menuWillOpen_(None)
        self.app.index_job.set_result(index)
        self.app._tick(None)
        index.match.assert_not_called()
        self.app.listener.menuDidClose_(None)
        self.click("pin")
        self.app._tick(None)
        titles = [title.split()[0] if title else None for title in self.visible_menu()[3:]]
        self.assertEqual(titles, ["词卡", None, "effect", None, "flower", None,
                                  "invoked", "invoking", None, "evoke", None, "more"])
        with patch.object(mac, "open_dictionary") as lookup:
            row = self.app.related_rows[3][1][1]
            row.callback(row)
            lookup.assert_called_once_with("invoking")
            root = self.app.related_rows[4][1][0]
            root.callback(root)
            lookup.assert_called_with("evoke")
        self.assertEqual(self.s.current, "reluctant")

    def test_related_limits(self):
        from wordbar.app import mac
        self.s.import_words("forms", ["invoke"])
        self.app._render()
        with patch.object(mac, "related_limits", return_value=None):
            self.click("related_limits")
        self.assertEqual(self.s.cfg.form_limit, 3)
        with patch.object(mac, "related_limits", return_value={key: 0 for key in RELATED_LIMITS}):
            self.click("related_limits")
        self.assertEqual(self.visible_menu()[3:], ["词卡", None, "more"])
        self.assertEqual(self.s.cfg.form_limit, 0)
        self.assertEqual(self.s.cfg.root_limit, 0)

    def test_inline_settings(self):
        items = self.app.items
        daily = ("new_limit", "review_limit", "reset_hour", "keep_going")
        self.assertEqual(items["display"].title, "状态栏显示  ·  纯英文")
        self.assertTrue(items["zh_limit"].hidden)
        self.click("displaybilingual")
        self.assertEqual(items["display"].title, "状态栏显示  ·  英文与中文")
        self.assertFalse(items["zh_limit"].hidden)
        self.assertTrue(items["reveal"].hidden)
        self.assertTrue(all(items[k].hidden for k in daily))
        self.click("modedaily")
        self.assertEqual(items["mode"].title, "学习模式  ·  每日计划")
        self.assertTrue(items["active"].hidden)
        self.assertTrue(all(not items[k].hidden for k in daily))
        self.click("modeloop")
        self.assertFalse(items["active"].hidden)
        self.assertTrue(all(items[k].hidden for k in daily))

    def test_last_word_and_undo(self):
        self.s.import_words("one", ["reluctant"])
        self.app._render()
        self.click("done")
        items = self.app.items
        self.assertTrue(items["done"].hidden and items["lookup"].hidden)
        self.assertTrue(self.app.menu["word_separator"]._menuitem.isHidden())
        self.assertEqual(self.visible_menu(), ["词卡", None, "more"])
        self.assertFalse(items["more"].hidden or items["undo"].hidden)
        self.click("undo")
        self.assertFalse(items["done"].hidden or items["lookup"].hidden)
        self.assertFalse(self.app.menu["word_separator"]._menuitem.isHidden())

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
        self.click("stats")
        self.click("miss")
        self.assertEqual(self.s.cards["reluctant"].state, "miss")
