"""Native macOS integrations. Only imported by the menu process."""
import ctypes as ct
from functools import lru_cache
import logging
from math import ceil
from pathlib import Path
import plistlib
import re
import subprocess
import sys
from urllib.parse import quote

import AppKit as A
from Foundation import NSObject, NSURL, NSMakeRect as rect

from .plan import MAX_RELATED, RELATED_LIMITS
from .words import ROOT

LABEL = "local.wordbar.study"
AGENT = Path.home() / "Library/LaunchAgents" / (LABEL + ".plist")


def set_login(enabled):
    if not enabled:
        AGENT.unlink(missing_ok=True)
        return
    if getattr(sys, "frozen", False):
        args = ["/usr/bin/open", str(Path(sys.executable).parents[2])]
    else:
        args = [sys.executable, str(ROOT / "main.py")]
    AGENT.parent.mkdir(parents=True, exist_ok=True)
    temp = AGENT.with_suffix(".tmp")
    temp.write_bytes(plistlib.dumps(dict(Label=LABEL, ProgramArguments=args, RunAtLoad=True)))
    temp.replace(AGENT)


class Range(ct.Structure):
    _fields_ = [("location", ct.c_long), ("length", ct.c_long)]


@lru_cache(maxsize=1)
def _services():
    cf = ct.CDLL("/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation")
    cs = ct.CDLL("/System/Library/Frameworks/CoreServices.framework/CoreServices")
    p, n, enc = ct.c_void_p, ct.c_long, ct.c_uint32
    def bind(fn, args, result):
        fn.argtypes, fn.restype = args, result
        return fn
    return (
        bind(cf.CFStringCreateWithBytes, [p, ct.c_char_p, n, enc, ct.c_bool], p),
        bind(cs.DCSCopyTextDefinition, [p, p, Range], p),
        bind(cf.CFStringGetLength, [p], n),
        bind(cf.CFStringGetCString, [p, ct.c_char_p, n, enc], ct.c_bool),
        bind(cf.CFRelease, [p], None),
    )


def system_definition(word):
    """Only ask for the current word. Both Create and Copy return owned objects."""
    try:
        make, lookup, length, copy, free = _services()
        raw, utf8 = word.encode("utf-8"), 0x08000100
        string = make(None, raw, len(raw), utf8, False)
        if not string:
            return ""
        try:
            result = lookup(None, string, Range(0, length(string)))
            if result:
                try:
                    out = ct.create_string_buffer(4 * length(result) + 1)
                    if copy(result, out, len(out), utf8):
                        return out.value.decode("utf-8")
                finally:
                    free(result)
        finally:
            free(string)
    except (AttributeError, OSError, UnicodeError, ct.ArgumentError):
        logging.exception("System Dictionary unavailable")
    return ""


def open_dictionary(word):
    url = NSURL.URLWithString_("dict://" + quote(word, safe=""))
    if url is None or not A.NSWorkspace.sharedWorkspace().openURL_(url):
        raise ValueError("未能打开系统词典，请在“词典”中启用英汉词典。")


@lru_cache(maxsize=1)
def voices():
    out = subprocess.check_output(["/usr/bin/say", "-v", "?"], text=True, timeout=5)
    result = {}
    for line in out.splitlines():
        match = re.match(r"^(.+?)\s+(en_(?:GB|US))\s+", line)
        if match:
            result.setdefault(match[2][-2:], []).append(match[1])
    return result


class Speaker:
    process = None

    def stop(self):
        if self.process and self.process.poll() is None:
            self.process.terminate()

    def speak(self, word, accent):
        self.stop()
        choices = voices().get(accent, [])
        if not choices:
            raise ValueError("未安装所选口音的英语声音。请在系统设置中下载声音，或切换口音。")
        preferred = "Samantha" if accent == "US" else "Daniel"
        voice = preferred if preferred in choices else choices[0]
        self.process = subprocess.Popen(["/usr/bin/say", "-v", voice], stdin=subprocess.PIPE)
        # Keep word-list content out of command arguments and speech control directives.
        self.process.stdin.write(word.replace("[[", " ").encode("utf-8"))
        self.process.stdin.close()


class WBMenuTrackingDelegate(NSObject):
    def menuWillOpen_(self, menu):
        self.clock.hold("menu")

    def menuDidClose_(self, menu):
        self.clock.hold("menu", False)


def foreground():
    A.NSApplication.sharedApplication().activateIgnoringOtherApps_(True)


def alert(title, text="", buttons=("好",), view=None):
    foreground()
    dialog = A.NSAlert.alloc().init()
    dialog.setMessageText_(title)
    dialog.setInformativeText_(text)
    for button in buttons:
        dialog.addButtonWithTitle_(button)
    if view is not None:
        dialog.setAccessoryView_(view)
    return dialog.runModal() - 1000


def field(value, frame, size=13, bold=False, secondary=False):
    label = A.NSTextField.labelWithString_(value)
    label.setFrame_(frame)
    label.setFont_((A.NSFont.boldSystemFontOfSize_ if bold else A.NSFont.systemFontOfSize_)(size))
    label.setTextColor_(A.NSColor.secondaryLabelColor() if secondary else A.NSColor.labelColor())
    label.setMaximumNumberOfLines_(1)
    label.setLineBreakMode_(A.NSLineBreakByTruncatingTail)
    return label


class Header:
    """Keep short entries compact and scroll long definitions inside the menu."""
    MAX_BODY_HEIGHT = 250

    def __init__(self):
        self.view = A.NSView.alloc().initWithFrame_(rect(0, 0, 390, 100))
        self.title = field("", rect(20, 0, 350, 28), 20, True)
        self.sound = field("", rect(20, 0, 350, 20), 13, secondary=True)
        self.scroll = A.NSScrollView.alloc().initWithFrame_(rect(20, 8, 350, 24))
        self.scroll.setDrawsBackground_(False)
        self.scroll.setHasVerticalScroller_(True)
        self.scroll.setAutohidesScrollers_(True)
        self.meaning = A.NSTextView.alloc().initWithFrame_(rect(0, 0, 350, 24))
        self.meaning.setEditable_(False)
        self.meaning.setSelectable_(True)
        self.meaning.setDrawsBackground_(False)
        self.meaning.setHorizontallyResizable_(False)
        self.meaning.setVerticallyResizable_(True)
        self.meaning.setMinSize_((0, 0))
        self.meaning.setMaxSize_((350, 1000000))
        container = self.meaning.textContainer()
        container.setLineFragmentPadding_(0)
        container.setContainerSize_((350, 1000000))
        container.setWidthTracksTextView_(True)
        self.scroll.setDocumentView_(self.meaning)
        for child in (self.title, self.sound, self.scroll):
            self.view.addSubview_(child)

    def show(self, title, note, meaning):
        self.title.setStringValue_(title)
        self.sound.setStringValue_(note)
        self.meaning.setString_(meaning)
        self.meaning.setFont_(A.NSFont.systemFontOfSize_(13))
        self.meaning.setTextColor_(A.NSColor.labelColor())

        # Measure wrapped lines, including examples and English definitions.
        layout = self.meaning.layoutManager()
        container = self.meaning.textContainer()
        layout.ensureLayoutForTextContainer_(container)
        height = ceil(layout.usedRectForTextContainer_(container).size.height) + 4
        visible = min(self.MAX_BODY_HEIGHT, max(22, height))
        self.view.setFrameSize_((390, visible + 71))
        self.title.setFrameOrigin_((20, visible + 35))
        self.sound.setFrameOrigin_((20, visible + 12))
        self.scroll.setFrameSize_((350, visible))
        self.meaning.setFrameSize_((self.scroll.contentSize().width, max(height, visible)))
        self.meaning.setSelectedRange_((0, 0))
        self.meaning.scrollRangeToVisible_((0, 0))


def entry(title, hint, initial):
    box = A.NSTextField.alloc().initWithFrame_(rect(0, 0, 310, 25))
    box.setStringValue_(str(initial))
    box.setSelectable_(True)
    box.setEditable_(True)
    box.cell().setUsesSingleLineMode_(True)
    if alert(title, hint, ("确定", "取消"), box) == 0:
        return str(box.stringValue()).strip()
    return None


def related_limits(cfg):
    height = 32 * len(RELATED_LIMITS) + 4
    view = A.NSView.alloc().initWithFrame_(rect(0, 0, 240, height))
    controls = {}
    for i, (key, label) in enumerate(RELATED_LIMITS.items()):
        y = height - 32 * (i + 1)
        view.addSubview_(field(label, rect(0, y + 2, 112, 20)))
        popup = A.NSPopUpButton.alloc().initWithFrame_pullsDown_(rect(118, y, 122, 26), False)
        popup.addItemsWithTitles_(["不显示"] + [f"{n} 个" for n in range(1, MAX_RELATED + 1)])
        popup.selectItemAtIndex_(getattr(cfg, key))
        view.addSubview_(popup)
        controls[key] = popup
    if alert("关联词数量", "按下列顺序显示，每类最多显示所选数量。", ("确定", "取消"), view) == 0:
        return {key: int(popup.indexOfSelectedItem()) for key, popup in controls.items()}
    return None


def choose(title, hint, names):
    popup = A.NSPopUpButton.alloc().initWithFrame_pullsDown_(rect(0, 0, 330, 26), False)
    popup.addItemsWithTitles_(names)
    if alert(title, hint, ("确定", "取消"), popup) == 0:
        return popup.indexOfSelectedItem()
    return None


def select_file(save_as=None):
    foreground()
    if save_as:
        panel = A.NSSavePanel.savePanel()
        panel.setNameFieldStringValue_(save_as)
        panel.setPrompt_("导出")
    else:
        panel = A.NSOpenPanel.openPanel()
        panel.setAllowsMultipleSelection_(False)
        panel.setCanChooseDirectories_(False)
        panel.setCanChooseFiles_(True)
        panel.setPrompt_("读取词表")
        panel.setMessage_("请选择 UTF-8 文本，每行一个单词或词组。")
    panel.setAllowedFileTypes_(["txt"])
    if panel.runModal() == A.NSModalResponseOK:
        return Path(str(panel.URL().path()))
    return None
