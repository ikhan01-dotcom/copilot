"""Present answers as numbered points without changing the source used for recall."""
from functools import lru_cache
import re

_MARKER = re.compile(r"^(?:[-*•]|\d+[.)])\s+")
_LANGUAGE = re.compile(r"^(English|Hinglish):\s*", re.I)
_BREAK = re.compile(r"(?<!\be\.g\.)(?<!\bi\.e\.)(?<!\bMr\.)(?<!\bDr\.)(?<=[.!?।])\s+")


def points(text):
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        if _MARKER.match(line):
            yield _MARKER.sub("", line, count=1)
        else:
            yield from _BREAK.split(line)


@lru_cache(maxsize=128)
def numbered_answer(text):
    text = text.strip()
    if (text.startswith(("⏳", "❌", "⚠", "API Error", "English answer unavailable",
                         "Hinglish answer unavailable", "Answer unavailable"))
            or "```" in text):
        return text
    lines = []
    number = 0
    for line in text.splitlines():
        label = _LANGUAGE.match(line.strip())
        if label:
            if lines:
                lines.append("")
            lines.append(label.group(1).capitalize() + ":")
            number = 0
            line = line.strip()[label.end():]
        for point in points(line):
            number += 1
            lines.append(f"{number}. {point}")
    return "\n".join(lines)
