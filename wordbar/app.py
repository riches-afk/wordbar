"""WordBar • macOS menu controller. All UI operations run on the Cocoa main thread."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import datetime
import json
import logging
import subprocess
import time

import rumps
from rumps import events

from . import mac
from .plan import LABELS, MAX_RELATED, RELATED_LIMITS, Clock
from .related import RelatedIndex, forms
from .words import ROOT, Dictionary, read_list, short_zh, shorten, status

DISPLAYS = dict(english="纯英文", bilingual="英文与中文", phonetic="英文与音标", reveal="延时揭晓")
ORDERS = dict(mixed="混合模式", file="文件顺序", shuffle="随机不重复")
MODES = dict(loop="无限循环", daily="每日计划")
ACCENTS = dict(US="美式英语", GB="英式英语")


class WordBar(rumps.App):
    def __init__(self, study):
        super().__init__("WordBar", title="背单词", quit_button=None)
        self.study = study
        self.lexicon = Dictionary(fallback=mac.system_definition)
        self.related = self.index_job = None
        self.examples = json.loads((ROOT / "data/examples.json").read_text(encoding="utf-8"))
        self.clock = Clock()
        self.speaker = mac.Speaker()
        self.items = {}
        self.choices = {}
        self.checks = {}
        self._menu_setup()
        self.listener = mac.WBMenuTrackingDelegate.alloc().init()
        self.listener.clock = self.clock
        self.menu._menu.setDelegate_(self.listener)
        self.timer = rumps.Timer(self._tick, 0.25)
        self.welcome = not self.study.book
        self._render()
        events.before_start.register(self.timer.start)
        events.on_sleep.register(self._sleep)
        events.on_wake.register(self._wake)
        events.before_quit.register(self._quit)

    def _guard(self, fn):
        self.clock.hold("dialog")
        try:
            fn()
        except Exception as exc:
            logging.exception("Menu action failed")
            self.study.db.rollback()
            mac.alert("操作未完成", str(exc))
        finally:
            self.clock.hold("dialog", False)
            self._render()

    def _add(self, parent, key, title, action=None):
        handler = (lambda sender: self._guard(action)) if action else None
        item = rumps.MenuItem(title, callback=handler)
        parent.add(item)
        self.items[key] = item
        return item

    def _options(self, parent, key, title, options):
        sub = self._add(parent, key, title)
        self.choices[key] = (title, options)
        for val, label in options.items():
            self._add(sub, key + val, label, lambda v=val: self._config(**{key: v}))

    def _toggle(self, parent, key, title):
        self.checks[key] = self._add(parent, key, title, lambda: self._config(
            **{key: not getattr(self.study.cfg, key)}))

    def _menu_setup(self):
        m = self.menu
        add = self._add
        add(m, "done", "🟢  已掌握", lambda: self._mark("done"))
        add(m, "lookup", "📖  在字典中查看", lambda: mac.open_dictionary(self.study.current))
        m["word_separator"] = None
        self.header = mac.Header()
        add(m, "header", "词卡")._menuitem.setView_(self.header.view)
        self.related_rows = []
        for key in RELATED_LIMITS:
            m[key] = None
            rows = [rumps.MenuItem(f"{key}_{i}") for i in range(MAX_RELATED)]
            for row in rows:
                m.add(row)
            self.related_rows.append((m[key]._menuitem, rows))
        m.add(None)
        more = add(m, "more", "more")
        add(more, "speak", "播放发音", self._speak)
        add(more, "miss", "🔴  不认识", lambda: self._mark("miss"))
        add(more, "known", "🟡  认识", lambda: self._mark("known"))
        add(more, "undo", "撤销上次标记", lambda: self._move(self.study.undo))
        more["navigation_separator"] = None
        add(more, "prev", "上一个单词", lambda: self._move(self.study.previous))
        add(more, "next", "下一个单词", lambda: self._move(self.study.next))
        add(more, "pin", "固定当前单词", lambda: self._hold("pin"))
        add(more, "pause", "暂停学习", lambda: self._hold("paused"))

        more.add(None)
        add(more, "display_heading", "显示设置")
        self._options(more, "display", "状态栏显示", DISPLAYS)
        add(more, "interval", "切换间隔…", self._interval)
        add(more, "reveal", "揭晓时间…", self._reveal)
        add(more, "zh_limit", "中文长度…", lambda: self._number("zh_limit", "中文长度", "1–20 个字符"))
        add(more, "related_limits", "关联词数量…", self._related_limits)
        self._toggle(more, "progress", "在状态栏显示进度")

        more.add(None)
        add(more, "study_heading", "学习设置")
        self._options(more, "order", "播放顺序", ORDERS)
        self._options(more, "mode", "学习模式", MODES)
        self._toggle(more, "spaced", "间隔复习")
        add(more, "active", "活跃词数…", lambda: self._number(
            "active", "活跃词数", "无限循环模式下，掌握一个自动补入一个。输入 0 使用全部词。"))
        for key, name, hint in [
            ("new_limit", "每日新词", "当天首次展示的新词上限"),
            ("review_limit", "每日复习", "每天预留给旧词的名额"),
            ("reset_hour", "每日重置", "输入本地时间 0–23，0 表示午夜。")]:
            add(more, key, name + "…", lambda k=key, n=name, h=hint: self._number(k, n, h))
        self._toggle(more, "keep_going", "完成计划后继续轮播")

        more.add(None)
        add(more, "other_heading", "其他设置")
        self._toggle(more, "auto_speak", "切换时自动发音")
        self._options(more, "accent", "发音口音", ACCENTS)
        add(more, "login", "登录时启动", lambda: mac.set_login(not mac.AGENT.exists()))

        more.add(None)
        add(more, "books_heading", "词书与数据")
        add(more, "summary", "当前进度")
        add(more, "stats", "学习统计…", self._stats)
        add(more, "import", "导入词表…", self._import)
        books = add(more, "books", "词书管理")
        add(books, "switch", "切换词书…", self._switch)
        add(books, "sample", "载入示例词书", lambda: self._import(sample=True))
        books["export_separator"] = None
        add(books, "misses", "导出不认识的词…", lambda: self._export(True))
        add(books, "remaining", "导出全部未掌握的词…", lambda: self._export(False))
        books["restore_separator"] = None
        add(books, "restore", "恢复已掌握的词…", self._restore)
        add(books, "reset", "重置当前词书进度…", self._reset)

        more.add(None)
        more.add(rumps.MenuItem("退出 WordBar", callback=rumps.quit_application))

    def _config(self, **changes):
        self._save(replace(self.study.cfg, **changes))

    def _related_limits(self):
        limits = mac.related_limits(self.study.cfg)
        if limits is not None:
            self._config(**limits)

    def _save(self, cfg):
        prev = self.study.current
        self.study.configure(cfg)
        if self.study.current != prev:
            self._changed()
        else:
            self.clock.reset()

    def _number(self, key, title, hint):
        raw = mac.entry(title, hint, getattr(self.study.cfg, key))
        if raw is not None:
            if not raw.isdecimal():
                raise ValueError("请填写整数。")
            self._config(**{key: int(raw)})

    def _interval(self):
        raw = mac.entry("自动切换间隔", "输入秒数，或使用 m 表示分钟，例如 90 或 2.5m。揭晓时间将等比例调整。",
                        self.study.cfg.interval)
        if raw is None:
            return
        try:
            n = float(raw[:-1]) * 60 if raw.lower().endswith("m") else float(raw)
            if not n.is_integer():
                raise ValueError()
        except ValueError:
            raise ValueError("请填写能换算成整秒的时长。") from None
        self._save(self.study.cfg.resized(int(n)))

    def _reveal(self):
        cfg = self.study.cfg
        raw = mac.entry("延时揭晓", f"输入开始显示中文的秒数，须小于 {cfg.interval} 秒。",
                        f"{cfg.reveal:g}")
        if raw is not None:
            try:
                n = float(raw)
            except ValueError:
                raise ValueError("请填写秒数，如 15 或 1.5。") from None
            self._config(reveal=n)

    def _import(self, sample=False):
        path = ROOT / "data/sample.txt" if sample else mac.select_file()
        if not path:
            return
        info = read_list(path)
        count = len(info.words)
        hits = self.lexicon.coverage(info.words)
        desc = (f"原始 {info.lines} 行，空行 {info.blanks}，重复 {info.duplicates}\n"
                f"有效词条 {count}，离线匹配 {hits}，未收录 {count-hits}\n\n"
                "导入后独立保存。不会修改或跟踪原文件。")
        if self.study.book:
            desc += f"\n当前词书为「{self.study.name}」。"
            buttons = ("新建词书", "追加", "替换…", "取消")
        else:
            buttons = ("开始学习", "取消")
        answer = mac.alert(path.name, desc, buttons)
        if answer < 0 or answer >= len(buttons) - 1:
            return
        mode = ("new", "append", "replace")[answer]
        if mode == "replace" and mac.alert("替换当前词书？",
                "保留同名单词的学习记录。新文件中没有的单词及其记录会从当前词书移除。",
                ("取消", "替换")) != 1:
            return
        added = self.study.import_words("示例词书" if sample else path.name, info.words, mode)
        self._changed()
        if mode == "append":
            mac.alert("追加完成", f"新增 {added} 个词，已跳过词书中已有的词。")

    def _switch(self):
        books = self.study.books()
        idx = mac.choose("切换词书", "每本词书独立保存学习进度。",
                         [f"{i}  ·  {n}" for i, n in books.items()])
        if idx is not None:
            self._move(lambda: self.study.switch(list(books)[idx]))

    def _restore(self):
        done = [w for w, c in self.study.cards.items() if c.state == "done"]
        if not done:
            return mac.alert("当前没有已掌握的词")
        answer = mac.alert("恢复已掌握的词", f"共 {len(done)} 个，恢复后将重新加入学习范围。",
                           ("指定单词…", "全部恢复", "取消"))
        if answer == 0:
            text = mac.entry("恢复单词", "输入单词或词组", "")
            if text is None:
                return
            word = next((w for w in done if w.casefold() == text.casefold()), None)
            if not word:
                raise ValueError("当前词书中没有这个已掌握的词。")
            self._move(lambda: self.study.restore(word))
        elif answer == 1:
            self._move(self.study.restore)

    def _reset(self):
        if mac.alert("重置当前词书？", f"清除「{self.study.name}」的标记和学习统计，保留词表。该操作不能撤销。",
                     ("取消", "确认重置")) == 1:
            self._move(self.study.reset)

    def _export(self, misses):
        path = mac.select_file("不认识.txt" if misses else "未掌握.txt")
        if path:
            count = self.study.export(path, misses)
            mac.alert("导出完成", f"已保存 {count} 个词到 {path.name}。")

    def _stats(self):
        s = self.study
        states, actions, new, review = s.stats()
        lines = [f"全书 {len(s.cards)} 词   ·   当前学习范围 {len(s.pool())} 词",
                 "     ".join(f"{label} {states[key]}" for key, label in LABELS.items()),
                 "", f"今日展示 {actions['view']} 次   ·   主动学习 {len(s.marked)} 词",
                 f"其中新词 {new}，复习 {review}",
                 f"标记 {sum(actions.values()) - actions['view']} 次",
                 "     ".join(f"{LABELS[k]} {actions[k]}" for k in ("miss", "known", "done"))]
        if s.cfg.mode == "daily":
            lines += ["", f"今日计划上限   新词 {s.cfg.new_limit}   复习 {s.cfg.review_limit}"]
        mac.alert(s.name, "\n".join(lines))

    def _full_meaning(self, word, entry):
        parts = [entry.gloss]
        example = self.examples.get(word.casefold())
        if example:
            parts.append("\n".join(example))
        if entry.en and entry.en != entry.gloss:
            parts.append(entry.en)
        return "\n\n".join(parts)

    def _speak(self):
        self.speaker.speak(self.study.current, self.study.cfg.accent)

    def _hold(self, key):
        self.clock.hold(key, key not in self.clock.holds)
        if key in self.clock.holds:
            self.speaker.stop()

    def _mark(self, state):
        self._move(lambda: self.study.mark(state))

    def _move(self, action):
        action()
        self._changed()

    def _changed(self):
        self.clock.hold("pin", False)
        self.clock.reset()
        self.speaker.stop()
        if self.study.current and self.study.cfg.auto_speak and "paused" not in self.clock.holds:
            try:
                self._speak()
            except (OSError, ValueError, subprocess.SubprocessError) as exc:
                logging.warning("Automatic speech unavailable: %s", exc)

    def _sleep(self):
        self.clock.hold("sleep")
        self.speaker.stop()

    def _wake(self):
        self.clock.hold("sleep", False)

    def _quit(self):
        self.timer.stop()
        self.speaker.stop()
        self.study.db.close()

    def _tick(self, timer):
        if (self.index_job is not None and self.index_job.done()
                and not self.clock.holds.intersection({"menu", "dialog", "sleep"})):
            try:
                self.related = self.index_job.result()
            except Exception:
                logging.exception("Related-word index unavailable")
                self.related = RelatedIndex()
            self.index_job = None
            self._render_related()
        if self.clock.holds:
            return
        try:
            if self.welcome:
                self.welcome = False
                self._guard(self._welcome)
            elif self.study.rollover():
                self._changed()
                self._render()
            elif self.study.current:
                if self.clock.elapsed >= self.study.cfg.interval:
                    self._move(self.study.next)
                    self._render()
                elif self.study.cfg.display == "reveal":
                    self._render_title()
            elif self.wake_at is not None and time.time() >= self.wake_at:
                self._move(self.study.next)
                self._render()
        except Exception:
            logging.exception("Rotation stopped")
            self.clock.hold("paused")
            self.title = "已暂停 · WordBar"

    def _welcome(self):
        answer = mac.alert("欢迎使用 WordBar", "先选一份 TXT 词表，每行一个单词。\n也可以用 20 个示例词试一下。\n\n"
                           "默认每分钟换词，点击菜单栏单词查看中文并标记。", ("选取词表…", "试用示例", "稍后"))
        if answer in (0, 1):
            self._import(sample=answer == 1)

    def _render_title(self):
        s = self.study
        text = status(s.current, self.lexicon.lookup(s.current), s.cfg,
                      self.clock.elapsed, self.progress) if s.current else self.idle
        prefix = "Ⅱ " if "paused" in self.clock.holds else "• " if "pin" in self.clock.holds else ""
        if self.title != prefix + text:
            self.title = prefix + text

    def _render_related(self):
        word, cfg = self.study.current, self.study.cfg
        if (word and self.related is None and self.index_job is None
                and (cfg.spelling_limit or cfg.sound_limit or cfg.homophone_limit or cfg.root_limit)):
            pool = ThreadPoolExecutor(max_workers=1)
            self.index_job = pool.submit(RelatedIndex.load, self.lexicon.path)
            pool.shutdown(wait=False)
        # Forms are available immediately, even while the index is loading.
        groups = (self.related or RelatedIndex()).match(self.lexicon, word or "", cfg)
        roles = forms(self.lexicon, word) if groups[3] else {}
        for (separator, rows), group in zip(self.related_rows, groups):
            separator.setHidden_(not group)
            for i, row in enumerate(rows):
                row.hidden = i >= len(group)
                if row.hidden:
                    continue
                name = group[i]
                entry = self.lexicon.lookup(name, offline=True)
                sound = f"/{shorten(entry.sound, 20)}/" if entry.sound else ""
                parts = (shorten(name, 22), sound, roles.get(name) or short_zh(entry.zh, 12))
                row.title = "    ".join(part for part in parts if part)
                row.set_callback(lambda sender, w=name: self._guard(lambda: mac.open_dictionary(w)))

    def _render(self):
        s, cfg, items = self.study, self.study.cfg, self.items
        mastered = sum(c.state == "done" for c in s.cards.values())
        self.progress = f"{mastered}/{len(s.cards)}"
        self.wake_at = None
        if s.current:
            e = self.lexicon.lookup(s.current)
            note = "    ·    ".join(x for x in (f"/{e.sound}/" if e.sound else "",
                                    LABELS[s.card.state], "系统词典" if e.system else "") if x)
            self.header.show(s.current, note, self._full_meaning(s.current, e))
        else:
            if not s.book:
                self.idle, tip = "背单词", "在 more 中导入 TXT 词表，或从「词书管理」载入示例。"
            elif len(s.cards) == mastered:
                self.idle, tip = "全部掌握", "可以继续导入或恢复单词。"
            else:
                self.wake_at = s.next_due()
                if self.wake_at:
                    due_time = datetime.fromtimestamp(self.wake_at)
                    self.idle = due_time.strftime(
                        "复习 %H:%M" if due_time.date() == datetime.now().date() else "复习 %m/%d")
                    tip = due_time.strftime("下次复习  %m 月 %d 日  %H:%M")
                else:
                    self.idle, tip = "今日完成", "新的学习周期开始后会自动继续。"
            self.header.show(self.idle, s.name or "WordBar", tip)
        self._render_title()
        self._render_related()
        for k in ("speak", "lookup", "miss", "known", "done", "pin", "next"):
            items[k].hidden = not bool(s.current)
        for k in ("stats", "summary", "restore", "reset", "remaining", "misses"):
            items[k].hidden = not bool(s.book)
        self.menu["word_separator"]._menuitem.setHidden_(not bool(s.current))
        items["more"]["navigation_separator"]._menuitem.setHidden_(not (s.current or s.undo_data))
        for key in ("export_separator", "restore_separator"):
            items["books"][key]._menuitem.setHidden_(not bool(s.book))
        items["switch"].hidden = len(s.books()) < 2
        items["prev"].hidden = not bool(s.history)
        items["undo"].hidden = not bool(s.undo_data)
        if s.undo_data:
            items["undo"].title = "撤销标记  ·  " + shorten(s.undo_data[0].word, 20)
        items["pause"].title = "继续学习" if "paused" in self.clock.holds else "暂停学习"
        items["pin"].title = "取消固定" if "pin" in self.clock.holds else "固定当前单词"
        items["summary"].title = f"{shorten(s.name, 14)}  ·  已掌握 {self.progress}  ·  今日 {len(s.marked)}"
        items["interval"].title = f"切换间隔  ·  {cfg.interval} 秒…"
        items["reveal"].title = f"揭晓时间  ·  {cfg.reveal:g} 秒…"
        items["reveal"].hidden = cfg.display != "reveal"
        items["zh_limit"].hidden = cfg.display not in ("bilingual", "reveal")
        items["zh_limit"].title = f"中文长度  ·  {cfg.zh_limit} 字…"
        items["active"].title = f"活跃词数  ·  {cfg.active or '全部'}…"
        items["active"].hidden = cfg.mode != "loop"
        for key in ("new_limit", "review_limit", "reset_hour", "keep_going"):
            items[key].hidden = cfg.mode != "daily"
        items["new_limit"].title = f"每日新词  ·  {cfg.new_limit}…"
        items["review_limit"].title = f"每日复习  ·  {cfg.review_limit}…"
        items["reset_hour"].title = f"每日重置  ·  {cfg.reset_hour:02d}:00…"
        items["login"].state = int(mac.AGENT.exists())
        for key, (title, options) in self.choices.items():
            selected = getattr(cfg, key)
            items[key].title = f"{title}  ·  {options[selected]}"
            for val in options:
                items[key + val].state = int(selected == val)
        for key, item in self.checks.items():
            item.state = int(getattr(cfg, key))
