"""
The text of the Terms and Conditions (T&C), read from `terms_text.md`.

How it works: you download the T&C document as Markdown, save it as `terms_text.md` next to bot.py, and redeploy.
The reader shows that text exactly as it is, in blocks of 3 to 4 clauses. A fingerprint (SHA-256) of the text is taken, so every
signature is tied to the exact words the member read.

A clause starts with a bold line such as  **7. Ownership of the Loan/Gift.**  and runs until the next clause. Everything from
"Part B" onwards (the change log, open items and signing notes) is not part of the member's text and is ignored.
"""
import hashlib
import os
import re
from pathlib import Path

TEXT_FILE = Path(os.getenv("TERMS_TEXT_FILE", "") or Path(__file__).with_name("terms_text.md"))

_BOLD_HEADING = re.compile(r"^\*\*\s*(\d{1,2})\s*\\?\.\s*(.+?)\s*\*\*$")
_PLAIN_HEADING = re.compile(r"^(?:#+\s*)?(\d{1,2})\s*\\?\.\s+(\S[^\n]{2,100})$")
_STOP = re.compile(r"^#*\s*\**\s*part\s+b\b", re.I)
_UNESCAPE = re.compile(r"\\([\\`*_{}\[\]()#+\-.!|<>])")
# A leftover note in square brackets, such as [Open: ...] or [Parked ...], means the text is not final.
PLACEHOLDER = re.compile(r"\[(?:open|parked|tbd|to be|placeholder|todo)[^\]]*\]", re.I)
MIN_CLAUSES_LIVE = 30


def _clean(line: str) -> str:
    return _UNESCAPE.sub(r"\1", line).strip()


def parse(markdown: str) -> list[dict]:
    """Return the clauses: [{"no": 1, "title": "...", "body": ["line", "line", ...]}, ...]"""
    clauses, current, expected = [], None, 1
    for raw in markdown.splitlines():
        line = raw.strip()
        if not line:
            continue
        if clauses and _STOP.match(line):
            break
        m = _BOLD_HEADING.match(line) or _PLAIN_HEADING.match(line)
        if m and int(m.group(1)) == expected:
            title = _clean(m.group(2)).replace("**", "").strip().rstrip(".").strip()
            current = {"no": expected, "title": title, "body": []}
            clauses.append(current)
            expected += 1
            continue
        if current is not None and set(line) - set("-_*| "):
            current["body"].append(_clean(line))
    return clauses


def make_blocks(clauses: list[dict]) -> list[list[dict]]:
    """Group the clauses into blocks of 3 to 4 (as evenly as possible), in order."""
    n = len(clauses)
    if n == 0:
        return []
    count = -(-n // 4)                       # the fewest blocks that keep every block at 4 clauses or fewer
    base, extra = divmod(n, count)
    blocks, i = [], 0
    for b in range(count):
        size = base + (1 if b < extra else 0)
        blocks.append(clauses[i:i + size])
        i += size
    return blocks


def fingerprint(clauses: list[dict]) -> str:
    text = "\n".join(f"{c['no']}. {c['title']}\n" + "\n".join(c["body"]) for c in clauses)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def full_text(clauses: list[dict]) -> str:
    return "\n\n".join(f"{c['no']}. {c['title']}\n" + "\n".join(c["body"]) for c in clauses)


def _version_label(markdown: str) -> str:
    m = re.search(r"version\s*(\d+(?:\.\d+)*)", "\n".join(markdown.splitlines()[:40]), re.I)
    return f"v{m.group(1)}" if m else "draft"


_cache: dict = {"mtime": None, "data": None}


def load() -> dict:
    """The text, its blocks, its fingerprint and whether it is ready to show. Re-read automatically when the file changes."""
    try:
        mtime = TEXT_FILE.stat().st_mtime
    except OSError:
        return {"clauses": [], "blocks": [], "sha": "", "version": "", "ready": False, "live_ready": False,
                "problems": ["terms_text.md was not found next to bot.py"]}
    if _cache["mtime"] == mtime and _cache["data"]:
        return _cache["data"]
    md = TEXT_FILE.read_text(encoding="utf-8")
    clauses = parse(md)
    problems = []
    if len(clauses) < 3:
        problems.append(f"only {len(clauses)} clauses were found")
    elif len(clauses) < MIN_CLAUSES_LIVE:
        problems.append(f"only {len(clauses)} clauses were found (a full text has at least {MIN_CLAUSES_LIVE})")
    notes = sorted({m.group(0) for c in clauses for line in c["body"] + [c["title"]] for m in PLACEHOLDER.finditer(line)})
    if notes:
        problems.append("the text still has notes in square brackets: " + "; ".join(n[:60] for n in notes[:5]))
    data = {"clauses": clauses, "blocks": make_blocks(clauses), "sha": fingerprint(clauses) if clauses else "",
            "version": _version_label(md), "ready": len(clauses) >= 3, "live_ready": not problems, "problems": problems}
    _cache.update(mtime=mtime, data=data)
    return data


if __name__ == "__main__":
    sample = """# RDS Terms and Conditions (T&C): version 3 draft for approval

## Part A

**1. Parties and Purpose.**

This is the first clause.
(a) A sub-point.
(b) Another sub-point.

**2. Risk Disclosure.**

Second clause. A list inside it:
1. is not a clause heading
2. is not either

**3\\. Fees.**

Third clause with an escaped dot and a \\* star.

**4. The End.**

Fourth.

## Part B: change log

**5. This must be ignored.**
"""
    cl = parse(sample)
    assert [c["no"] for c in cl] == [1, 2, 3, 4], cl
    assert cl[0]["title"] == "Parties and Purpose" and cl[0]["body"] == ["This is the first clause.", "(a) A sub-point.", "(b) Another sub-point."]
    assert cl[1]["body"][1:] == ["1. is not a clause heading", "2. is not either"]
    assert cl[2]["title"] == "Fees" and "a * star" in cl[2]["body"][0]
    assert _version_label(sample) == "v3" and len(fingerprint(cl)) == 64
    for n in range(9, 80):
        fake = [{"no": i + 1} for i in range(n)]
        sizes = [len(b) for b in make_blocks(fake)]
        assert sum(sizes) == n and all(3 <= s <= 4 for s in sizes), (n, sizes)
    assert [len(b) for b in make_blocks([{}] * 37)] == [4, 4, 4, 4, 4, 4, 4, 3, 3, 3]
    assert PLACEHOLDER.search("see [Open: confirm this]") and not PLACEHOLDER.search("clause 24(a) [1]")
    print("terms_text self-check passed")
