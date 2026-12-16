"""Scheduling, wall-clock review dates and a separate pause-aware display clock."""
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from itertools import islice
import random
import time

HOUR = 3600
DAY = 24 * HOUR
INTERVALS = (HOUR, DAY, 3 * DAY, 7 * DAY, 15 * DAY, 30 * DAY, 60 * DAY, 90 * DAY)
LABELS = {"new": "未标记", "miss": "不认识", "known": "认识", "done": "已掌握"}
RELATED_LIMITS = {"spelling_limit": "拼写相近", "sound_limit": "发音相近",
                  "homophone_limit": "发音相同", "form_limit": "词形变化",
                  "root_limit": "历史同根词"}
MAX_RELATED = 8


@dataclass(frozen=True)
class Settings:
    interval: int = 60
    reveal: float = 40
    display: str = "english"
    progress: bool = False
    zh_limit: int = 6
    mode: str = "loop"
    order: str = "mixed"
    active: int = 100
    spaced: bool = True
    new_limit: int = 20
    review_limit: int = 50
    keep_going: bool = True
    reset_hour: int = 0
    auto_speak: bool = False
    accent: str = "US"
    spelling_limit: int = 3
    sound_limit: int = 3
    homophone_limit: int = 3
    form_limit: int = 3
    root_limit: int = 3

    def __post_init__(self):
        for value, lo, hi, name in (
            (self.interval, 1, 86400, "切换秒数"), (self.zh_limit, 1, 20, "中文长度"),
            (self.active, 0, 1000000, "活跃词数"), (self.new_limit, 1, 100000, "每日新词"),
            (self.review_limit, 1, 100000, "每日复习"), (self.reset_hour, 0, 23, "重置小时"),
            *((getattr(self, key), 0, MAX_RELATED, label) for key, label in RELATED_LIMITS.items()),
        ):
            if type(value) is not int or not lo <= value <= hi:
                raise ValueError(f"{name}应为 {lo} 到 {hi} 的整数。")
        if not 0 < self.reveal < self.interval:
            raise ValueError("揭晓时间必须大于 0，且小于切换时间。")
        if (self.display not in {"english", "bilingual", "phonetic", "reveal"}
                or self.order not in {"file", "shuffle", "mixed"}
                or self.mode not in {"loop", "daily"} or self.accent not in {"US", "GB"}):
            raise ValueError("设置选项无效。")

    def resized(self, seconds):
        return replace(self, interval=seconds, reveal=self.reveal / self.interval * seconds)

    def day(self, now):
        return (datetime.fromtimestamp(now) - timedelta(hours=self.reset_hour)).date().isoformat()


@dataclass(frozen=True)
class Card:
    word: str
    pos: int
    state: str = "new"
    streak: int = 0
    due: float = 0
    first_day: str = ""
    last_seen: float = 0

    def mark(self, state, now):
        if state == "miss":
            return replace(self, state=state, streak=0, due=now + 600)
        if state == "known":
            delay = INTERVALS[min(self.streak, len(INTERVALS) - 1)]
            return replace(self, state=state, streak=self.streak + 1, due=now + delay)
        if state == "done":
            return replace(self, state=state, streak=0, due=0)
        raise ValueError(state)


def scope(cards, cfg, day, today, now):
    remaining = (c for c in cards if c.state != "done")
    if cfg.mode == "loop":
        return list(islice(remaining, cfg.active or None))
    # Keep today's cohort stable after a mark, including mastered entries in quotas.
    n_new, n_old = cfg.new_limit, cfg.review_limit
    pool, fresh, old = [], [], []
    for c in cards:
        if c.word in today:
            if c.first_day == day:
                n_new -= 1
            else:
                n_old -= 1
            if c.state != "done":
                pool.append(c)
        elif c.state != "done":
            (old if c.first_day else fresh).append(c)
    # Reserve the earliest review slots first, rotating yesterday's passive words.
    def review_priority(c):
        if not cfg.spaced:
            return (0, c.last_seen, c.pos)
        if c.due and c.due <= now:
            return (0, c.due, c.pos)
        return (2 if c.due else 1, c.due or c.last_seen, c.pos)

    old.sort(key=review_priority)
    pool.extend(fresh[:max(0, n_new)])
    pool.extend(old[:max(0, n_old)])
    return sorted(pool, key=lambda c: c.pos)


def pick(pool, cfg, now, played, last, marked, last_was_review):
    """Choose one exposure. A due review jumps the queue once, never on every tick."""
    if cfg.mode == "daily" and not cfg.keep_going and all(c.word in marked for c in pool):
        return None
    eligible = [c for c in pool if not cfg.spaced or c.due <= now]
    if not eligible:
        return None
    if cfg.order == "mixed" and cfg.spaced:
        reviews = [c for c in eligible if c.due and c.last_seen < c.due]
        if reviews:
            if not last_was_review:
                return min(reviews, key=lambda c: (c.due, c.pos))
            # Interleave when there are still unseen new words in this round.
            fresh = [c for c in eligible if not c.due and c.word not in played]
            if fresh:
                return fresh[0]
            return min(reviews, key=lambda c: (c.due, c.pos))
    unplayed = [c for c in eligible if c.word not in played]
    if not unplayed:
        played.clear()
        unplayed = [c for c in eligible if c.word != last] or eligible
    if cfg.order == "shuffle":
        return random.choice(unplayed)
    return unplayed[0]


class Clock:
    """Track active time, excluding menu tracking, alerts, sleep, pause and pin."""
    def __init__(self, source=time.monotonic):
        self.source = source
        self.holds = set()
        self.reset()

    def reset(self):
        self.accumulated = 0.0
        self.start = self.source()

    @property
    def elapsed(self):
        return self.accumulated + (0 if self.holds else max(0, self.source() - self.start))

    def hold(self, reason, enabled=True):
        if enabled:
            self.accumulated = self.elapsed
            self.holds.add(reason)
        elif reason in self.holds:
            self.holds.remove(reason)
            if not self.holds:
                self.start = self.source()
