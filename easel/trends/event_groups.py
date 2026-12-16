"""Transient event groups for the cross-platform ranking. Never rewrite topic IDs."""
from __future__ import annotations

import re
import unicodedata
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime

# Strip reporting language before comparing the news itself. English names are
# single tokens so a long brand name alone cannot link unrelated stories.
_REPORTING = re.compile(
    r"如何(?:看待|评价|解读|看)|怎样(?:看待|评价|解读)|怎么看|官方回应|最新进展|"
    r"刚刚|正式|最新|回应|通报|解读|辟谣|消息称|网传|记者获悉"
)
_TOKEN = re.compile(r"[a-z]+|\d+(?:\.\d+)*|[\u3400-\u9fff]+")
_ANNOUNCEMENT = re.compile(r"^(.{2,12}?)(?:继续|再次|变更)?(?:发布|启动|宣布|发生|新增|确诊|召回)")
_WINDOW = 48 * 3600


def _normalize(text: str) -> str:
    text = unicodedata.normalize("NFKC", text).casefold()
    return _REPORTING.sub("", text).strip().replace("国行版", "国行").replace("新版模型", "新模型")


def _terms(text: str) -> set[str]:
    terms = set()
    for word in _TOKEN.findall(text):
        if word.isascii():
            terms.add(word)
        else:
            terms.update(word[i:i + 2] for i in range(len(word) - 1))
    return terms


@dataclass
class _Story:
    seen: float
    terms: set[str]
    context: set[str]
    numbers: set[str]
    headline: str


def _story(topic: dict, summary: str) -> _Story:
    headline = _normalize(topic["title"])
    terms = _terms(headline)
    return _Story(datetime.fromisoformat(topic["last_seen_at"]).timestamp(), terms,
                  _terms(_normalize(summary[:240])), {t for t in terms if t[0].isdigit()}, headline)


def _related(a: _Story, b: _Story) -> bool:
    if abs(a.seen - b.seen) > _WINDOW:
        return False
    if a.numbers - b.numbers and b.numbers - a.numbers:
        return False
    # Identical templates with different leading subjects (e.g. city alerts).
    left, right = a.headline, b.headline
    first, second = _ANNOUNCEMENT.match(left), _ANNOUNCEMENT.match(right)
    if first and second and first[1] not in second[1] and second[1] not in first[1]:
        return False
    shared = a.terms & b.terms
    chinese = sum(not term.isascii() for term in shared)
    names = {term for term in shared if term.isascii() and term.isalpha()}
    size = min(len(a.terms), len(b.terms))
    if chinese < 2:
        # Bare release names may link to launch coverage. Two stories
        # demonstrating different uses of one product must remain separate.
        bare = any(all(t.isascii() for t in story.terms) for story in (a, b))
        version = any("." in n for n in a.numbers & b.numbers)
        return bool(bare and names and (version or sum(len(t) >= 4 for t in names) >= 2))
    if len(shared) >= 5 and (len(shared) >= 0.5 * size or len(shared) >= 8):
        return True
    if len(shared) >= 4 and len(shared) >= 0.8 * size:
        return True
    # The summary can corroborate a short headline, never link two articles
    # on its own. Require a specific name in addition to the common phrase.
    for short, long in ((a, b), (b, a)):
        extra = (short.terms & long.context) - shared
        if len(shared) >= 3 and extra and len(shared) + len(extra) >= 0.5 * len(short.terms):
            if names or any(t.isascii() and t.isalpha() for t in extra):
                return True
    return False


def annotate_event_groups(topics: list[dict], summaries: dict[int, str]) -> None:
    """Keep ranking order and require a direct match with the group's top story."""
    leaders: dict[int, _Story] = {}
    index: dict[str, list[int]] = defaultdict(list)
    for topic in topics:
        topic_id = topic["topic_id"]
        story = _story(topic, summaries.get(topic_id, ""))
        candidates = {leader for term in story.terms for leader in index[term]}
        matches = (leader for leader in candidates if _related(story, leaders[leader]))
        leader = max(matches, key=lambda key: (len(story.terms & leaders[key].terms), -key), default=None)
        if leader is None:
            leaders[topic_id] = story
            for term in story.terms:
                index[term].append(topic_id)
        else:
            topic["event_group_id"] = leader
