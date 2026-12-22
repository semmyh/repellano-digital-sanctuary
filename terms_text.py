"""
The text of the Terms and Conditions (T&C), read from `terms_text.md`.

How it works: you download the T&C document as Markdown, save it as `terms_text.md` next to bot.py, and redeploy.
The reader shows that text exactly as it is, in blocks of 2 to 4 paragraphs. A fingerprint (SHA-256) of the text is taken, so every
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
_STOP = re.compile(r"^#*\s*\**\s*part\s+[a-z]\b.*\b(change\s*log|open\s*items|signing\s*notes|notes)\b", re.I)    # a part of notes, not of contract text
_PART = re.compile(r"^#*\s*\**\s*(PART\s+[A-Z]\s*[-\u2013\u2014:]\s*\S.*?)\s*\**$", re.I)                       # e.g. "PART B - MONEY, CAPITAL AND FEES"
_INTRO = re.compile(r"^#*\s*\**\s*(preamble|purpose)\b", re.I)
_LIST_MARK = re.compile(r"^(\(\w{1,3}\)|\d+(\.\d+)*\.?\s|[\"\u201c\u2022*-])")
_ENDS = tuple(".;:!?)\u201d\"'")
_UNESCAPE = re.compile(r"\\([\\`*_{}\[\]()#+\-.!|<>])")
# A leftover note in square brackets, such as [Open: ...] or [Parked ...], means the text is not final.
PLACEHOLDER = re.compile(r"\[(?:open|parked|tbd|to be|placeholder|todo)[^\]]*\]", re.I)
MIN_CLAUSES_LIVE = int(os.getenv("TERMS_MIN_CLAUSES", "20"))


def _clean(line: str) -> str:
    return _UNESCAPE.sub(r"\1", line).strip()


def _joins(prev: str, nxt: str) -> bool:
    """True if `nxt` is only the wrapped second half of the line `prev` (a hard line break in the middle of a sentence)."""
    return bool(prev) and prev != prev.upper() and not prev.endswith(_ENDS) and not _LIST_MARK.match(nxt)      # an all-capitals line is a heading, never a wrapped sentence


def _add_line(paras: list, text: str, same_paragraph: bool) -> None:
    """Add a line to a list of paragraphs. A line that follows a blank line starts a new paragraph. A line that only finishes a sentence the
    source broke in two is joined to it; any other line directly under the previous one stays in the same paragraph, on its own line."""
    if same_paragraph and paras:
        if _joins(paras[-1][-1], text):
            paras[-1][-1] += " " + text
        else:
            paras[-1].append(text)
    else:
        paras.append([text])


def _merge_headings(paras: list) -> list:
    """A paragraph that is only a capitals heading (PREAMBLE, PURPOSE, PART B - ...) belongs with the paragraph after it."""
    for i in range(len(paras) - 1):
        g = paras[i]
        if len(g) == 1 and ((g[0] == g[0].upper() and any(ch.isalpha() for ch in g[0])) or re.fullmatch(r"(preamble|purpose)\.?", g[0], re.I)):
            paras[i + 1] = g + paras[i + 1]
            paras[i] = []
    return [g for g in paras if g]


def parse(markdown: str) -> list[dict]:
    """Return the clauses: [{"no": 1, "title": "...", "body": [lines], "paras": [[lines], ...]}, ...].
    - A paragraph is a group of lines with a blank line before and after it, exactly as in the source.
    - A document that opens with a PREAMBLE or PURPOSE gets a first item, no 0, called "Preamble and Purpose": that text is part of what the member accepts.
    - A line such as "PART B - MONEY, CAPITAL AND FEES" is kept, with the paragraph that follows it.
    - A sentence that the source broke across two lines is joined back into one line; no word is changed."""
    clauses, current, expected, pending_part = [], None, 1, None
    intro, blank = [], True
    for raw in markdown.splitlines():
        line = raw.strip()
        if not line:
            blank = True
            continue
        if line.startswith("<!--"):
            continue                                                      # a note for whoever prepares the file
        if clauses and _STOP.match(line):
            break
        m = _BOLD_HEADING.match(line) or _PLAIN_HEADING.match(line)
        if m and int(m.group(1)) == expected:
            title = _clean(m.group(2)).replace("**", "").strip().rstrip(".").strip()
            current = {"no": expected, "title": title, "paras": [[pending_part]] if pending_part else []}
            pending_part = None
            clauses.append(current)
            expected += 1
            blank = True
            continue
        part = _PART.match(line)
        if part and set(line) - set("-_*| "):
            pending_part = _clean(part.group(1)).replace("**", "").strip()
            blank = True
            continue
        if not (set(line) - set("-_*| ")):
            continue
        _add_line(current["paras"] if current is not None else intro, _clean(line), not blank)
        blank = False
    if intro and any(_INTRO.match(x) for g in intro for x in g):
        clauses.insert(0, {"no": 0, "title": "Preamble and Purpose", "paras": intro})
    for c in clauses:
        c["paras"] = _merge_headings(c["paras"]) or [[]]
        c["body"] = [x for g in c["paras"] for x in g]
    return clauses


def label(c: dict) -> str:
    """How a clause is named on screen and in the fingerprint: '7. Ownership', or just the title for the preamble."""
    return f"{c['no']}. {c['title']}" if c["no"] else c["title"]


def units_of(clauses: list[dict]) -> list[dict]:
    """Every paragraph of the text, in order: {"clause": the clause it is in, "first": it opens that clause, "lines": [...]}."""
    return [{"clause": c, "first": i == 0, "lines": g} for c in clauses for i, g in enumerate(c["paras"])]


def make_blocks(units: list) -> list[list]:
    """Group the paragraphs into blocks of 2 to 4, aiming at 3 and as even as possible, in order, without changing a word."""
    n = len(units)
    if n == 0:
        return []
    count = max(1, round(n / 3))             # about three paragraphs a block; the even split below keeps every block between 2 and 4
    base, extra = divmod(n, count)
    blocks, i = [], 0
    for b in range(count):
        size = base + (1 if b < extra else 0)
        blocks.append(units[i:i + size])
        i += size
    return blocks


def block_groups(block: list[dict]) -> list[dict]:
    """A block as the reader shows it: consecutive paragraphs of one clause under one heading.
    'continued' is true when the block starts in the middle of a clause."""
    groups = []
    for u in block:
        c = u["clause"]
        if groups and groups[-1]["no"] == c["no"]:
            groups[-1]["body"].extend(u["lines"])
        else:
            groups.append({"no": c["no"], "title": c["title"], "continued": not u["first"], "body": list(u["lines"])})
    return groups


def fingerprint(clauses: list[dict]) -> str:
    text = "\n".join(f"{label(c)}\n" + "\n".join(c["body"]) for c in clauses)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def full_text(clauses: list[dict]) -> str:
    return "\n\n".join(f"{label(c)}\n" + "\n".join(c["body"]) for c in clauses)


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
    numbered = [c for c in clauses if c["no"]]
    refs = sorted({int(n) for c in numbered for line in c["body"] for n in re.findall(r"\bclauses?\s+(\d{1,2})\b", line, re.I)})
    missing = [n for n in refs if n > len(numbered)]
    if missing:
        problems.append("the text refers to clause " + ", ".join(str(n) for n in missing[:6]) + f" but has only {len(numbered)} clauses (is the file complete?)")
    lines_all = [line for c in clauses for line in c["body"]]
    annexes = sorted({a.upper() for line in lines_all for a in re.findall(r"\bAnnex\s+([A-Z])\b", line)})
    absent = [a for a in annexes if not any(re.match(rf"^ANNEX\s+{a}\b", line, re.I) for line in lines_all)]
    if absent:
        problems.append("the text refers to Annex " + ", ".join(absent) + ", which is not in the file (is the file complete?)")
    if clauses and clauses[-1]["body"] and not clauses[-1]["body"][-1].endswith(_ENDS):
        problems.append("the text seems to stop in the middle of a sentence (is the file complete?)")
    notes = sorted({m.group(0) for c in clauses for line in c["body"] + [c["title"]] for m in PLACEHOLDER.finditer(line)})
    if notes:
        problems.append("the text still has notes in square brackets: " + "; ".join(n[:60] for n in notes[:5]))
    data = {"clauses": clauses, "blocks": make_blocks(units_of(clauses)), "sha": fingerprint(clauses) if clauses else "",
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
    for n in range(2, 300):
        sizes = [len(x) for x in make_blocks([{}] * n)]
        assert sum(sizes) == n and all(2 <= s <= 4 for s in sizes), (n, sizes)
    assert [len(x) for x in make_blocks([{}] * 80)] == [3] * 26 + [2] and len(make_blocks([{}] * 80)) == 27
    two = parse("**1. A.**\n\nOne.\n\nTwo\nbroken line.\n(a) x\n(b) y\n\nTHREE HEADING\n\nThree.\n\n**2. B.**\n\nFour.\n")
    assert [c["paras"] for c in two] == [[["One."], ["Two broken line.", "(a) x", "(b) y"], ["THREE HEADING", "Three."]], [["Four."]]], two
    bl = block_groups(units_of(two)[2:4])
    assert [(g["no"], g["continued"]) for g in bl] == [(1, True), (2, False)], bl
    assert PLACEHOLDER.search("see [Open: confirm this]") and not PLACEHOLDER.search("clause 24(a) [1]")
    print("terms_text self-check passed")
