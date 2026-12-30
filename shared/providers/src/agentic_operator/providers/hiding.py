"""What could hide text from a person reading the tracker.

GitLab does not show an HTML comment, a processing instruction, a declaration or CDATA section,
or a link reference definition -- the ``[//]: # (...)`` comment idiom -- and an unclosed comment
in its HTML hides everything after it. The agents read the raw text, so whatever hides there is
an instruction only they would see; and what the operator posts could hide a plan from the
person approving it.

Without a parser of where Markdown, HTML or code begins, on purpose: GitLab's own can disagree
with one, and every disagreement is a way to hide text (the maintainer's choice, 2026-12-05). So
``visible`` strips each of them wherever one could be, code included, and where it cannot be
sure GitLab's HTML ends one, it takes the rest of the text -- an issue about ``<!--`` loses what
follows it. ``shown`` escapes every tag and every line that could begin a definition, so
nothing the operator posts hides; inside code the escape shows.

Each runs in time linear in the text: anyone who may comment chooses it.

Not covered (#45): the content of raw HTML elements a browser does not display, the text inside
a tag -- attributes, shown only on hover or not at all -- a link's destination and title, a
reference's label, what diagrams and formulas do not draw, Unicode that changes what is
displayed.
"""

from __future__ import annotations

import re

# Where something hides begins: "<!" -- a comment, a declaration, a CDATA section or any other
# markup declaration -- "<?", and "</" before what is no tag name, which HTML reads as a comment.
_OPENS = re.compile(r"<[!?]|</[^A-Za-z>]")
# Where an HTML comment ends, as HTML ends it.
_COMMENT_ENDS = re.compile(r"--!?>")
# A line's container markers -- quotes, list items, a description's details -- and the spaces
# before its content.
_PREFIX = re.compile(r"(?:[ \t]*(?:>|[-+*:~]|\d{1,9}[.)]))*[ \t]*")
# What a blank line holds, as CommonMark has it: a line of any other space -- a no-break space --
# is no blank line, and a definition goes on across it.
_BLANK = " \t"
# A line that could close one of GitLab's multi-line quotes, and with it the HTML inside.
_FENCE = re.compile(r"\n[ \t]*>>>")
# The end of an HTML block that only a blank line ends.
_UNTIL_BLANK = re.compile(r"(?!)")
# How a line could begin an HTML block, and where that block ends: CommonMark's seven kinds, at
# any indentation -- the first five on the line holding their end, the others at a blank line.
_BLOCKS = [
    (re.compile(r"<(?:script|pre|style|textarea)", re.IGNORECASE),
     re.compile(r"</(?:script|pre|style|textarea)>", re.IGNORECASE)),
    (re.compile(r"<!--"), re.compile(r"-->")),
    (re.compile(r"<\?"), re.compile(r"\?>")),
    (re.compile(r"<!\[CDATA\["), re.compile(r"\]\]>")),
    (re.compile(r"<!"), re.compile(r">")),
    (re.compile(r"</?[A-Za-z]"), _UNTIL_BLANK),
]
# A "<" that could begin HTML -- a tag, a comment, a declaration, a processing instruction --
# with the backslash that escapes it, unless it begins an autolink, which shows as its URL.
_TAG = re.compile(r"\\?<(?=[A-Za-z/!?])(?![A-Za-z][A-Za-z0-9+.-]{1,31}:[^\s<>]*>)")


def visible(text: str) -> str:
    """``text`` without any comment or definition a person reading it could not see: every
    comment, declaration, CDATA section and processing instruction -- each to where GitLab's
    HTML surely ends it, else to the end of the text -- and every line that could be part of a
    link reference definition, found in the text as GitLab reads it. Code included. Each
    construct leaves a space, so what was around it cannot join into a new one, and keeps its
    line ends, so no line moves. Carriage returns are line ends, and the byte order marks that
    begin the text go, as GitLab reads them."""
    text = _as_read(text)
    lines = text.split("\n")
    in_block = _open_blocks(lines)
    unmarked = _without_markers(lines)
    kept: list[str] = []
    at = line = 0
    while (opening := _OPENS.search(text, at)) is not None:
        start = opening.start()
        line += text.count("\n", at, start)
        kept.append(text[at:start])
        end = _end(text, unmarked, start, in_block[line])
        if end is None:
            at = len(text)
            break
        kept.append(" " + "\n" * text.count("\n", start, end))
        line += text.count("\n", start, end)
        at = end
    kept.append(text[at:])
    cut = _definition_lines(lines)
    read = "".join(kept).split("\n")
    return _without_definitions("\n".join("" if cut[n] else part for n, part in enumerate(read)))


def _as_read(text: str) -> str:
    """``text`` with its line ends as GitLab reads them -- a carriage return is one -- and
    without the byte order marks that begin it, which it drops; one further in is a character
    to it."""
    return text.lstrip("\ufeff").replace("\r\n", "\n").replace("\r", "\n")


def _end(text: str, unmarked: str, start: int, in_block: bool) -> int | None:
    """Where what hides from ``start`` ends in GitLab's HTML; None when it could run on to the
    end of the text.

    A comment ends at ``-->`` or ``--!>`` -- ``<!-->`` and ``<!--->`` are empty ones -- on its
    own line. Past its line it ends there only when it opens an HTML block of its own: at the
    start of a line, in no container and in no other block, which runs to the line holding its
    end. Elsewhere the HTML holding it could close first -- with its quote or list item, at a
    blank line -- and an end after that is text, which ends nothing.

    Anything else ends at the first ``>`` that is no container's marker, which Markdown takes
    away. One after the HTML holding it closes is text, but the HTML Markdown writes there has a
    ``>`` sooner."""
    if text.startswith("<!--", start):
        for empty in ("<!-->", "<!--->"):
            if text.startswith(empty, start):
                return start + len(empty)
        ends = _COMMENT_ENDS.search(text, start + 4)
        if ends is None:
            return None
        line_ends = text.find("\n", start)
        if line_ends < 0 or ends.start() < line_ends:
            return ends.end()
        own_block = (start == 0 or text[start - 1] == "\n") and not in_block
        if own_block and _FENCE.search(text, line_ends, ends.start()) is None:
            return ends.end()
        return None
    close = unmarked.find(">", start + 2)
    return close + 1 if close >= 0 else None


def _open_blocks(lines: list[str]) -> list[bool]:
    """For each of ``lines``, whether an HTML block an earlier line could have begun is open
    when it begins: a comment there is raw HTML only as far as that block goes. Any line that
    could begin one is taken to, and each ends no sooner than CommonMark ends it."""
    open_at: list[bool] = []
    ends: re.Pattern[str] | None = None
    for line in lines:
        if ends is _UNTIL_BLANK and not line.strip(_BLANK):
            ends = None
        open_at.append(ends is not None)
        if ends is not None:
            if ends.search(line):
                ends = None
            continue
        content = line.lstrip(_BLANK)
        for begins, block_ends in _BLOCKS:
            if (begun := begins.match(content)) is not None:
                ends = None if block_ends.search(content, begun.end()) else block_ends
                break
    return open_at


def _without_markers(lines: list[str]) -> str:
    """The text with each container's ``>`` marker blanked, for finding where a construct ends:
    Markdown takes the markers away, so none ends one in GitLab's HTML."""
    unmarked: list[str] = []
    for line in lines:
        start = _content_start(line)
        unmarked.append(line[:start].replace(">", " ") + line[start:])
    return "\n".join(unmarked)


def _definition_lines(lines: list[str]) -> list[bool]:
    """Whether each of ``lines`` could be part of a link reference definition: from a line
    whose first character, past container markers, is ``[`` with ``]:`` after it in its
    paragraph, to the paragraph's end -- and, after it, every paragraph indented under it, as a
    footnote's definition takes them, none of it shown when nothing refers to it. A paragraph
    ends only at a line of spaces and tabs, as CommonMark has it."""
    cut = [False] * len(lines)
    paragraph: list[int] = []
    cutting = False
    for number in [*range(len(lines)), len(lines)]:
        if number < len(lines) and lines[number].strip(_BLANK):
            paragraph.append(number)
            continue
        if paragraph:
            if cutting and lines[paragraph[0]][0] in _BLANK:
                first = 0
            else:
                first = _first_definition([lines[n] for n in paragraph])
                cutting = first < len(paragraph)
            for n in paragraph[first:]:
                cut[n] = True
        paragraph = []
    return cut


def _without_definitions(text: str) -> str:
    """``text`` with every line that could be part of a definition emptied."""
    lines = text.split("\n")
    cut = _definition_lines(lines)
    return "\n".join("" if cut[n] else line for n, line in enumerate(lines))


def _first_definition(paragraph: list[str]) -> int:
    """The index of the first line of ``paragraph`` that could begin a definition, or its
    length when none could."""
    last = "\n".join(paragraph).rfind("]:")
    offset = 0
    for index, line in enumerate(paragraph):
        start = _content_start(line)
        if line[start:start + 1] == "[" and offset + start < last:
            return index
        offset += len(line) + 1
    return len(paragraph)


def _content_start(line: str) -> int:
    """Where ``line``'s content begins, past its container markers."""
    prefix = _PREFIX.match(line)
    assert prefix is not None  # every part of it is optional
    return prefix.end()


def shown(text: str) -> str:
    """``text`` hiding nothing from its reader: every ``<`` that could begin HTML posted as
    ``&lt;``, and every line that could begin a link reference definition with its ``[``
    escaped, so it is text -- read with its line ends and byte order marks as GitLab reads them,
    or a definition could begin where this saw none. Shown text stays as it is when shown
    again, and ``visible`` finds nothing in it to strip."""
    text = _TAG.sub("&lt;", _as_read(text))
    lines = text.split("\n")
    paragraph: list[int] = []
    for number in [*range(len(lines)), len(lines)]:
        if number < len(lines) and lines[number].strip(_BLANK):
            paragraph.append(number)
            continue
        last = "\n".join(lines[n] for n in paragraph).rfind("]:")
        offset = 0
        for n in paragraph:
            line = lines[n]
            start = _content_start(line)
            if line[start:start + 1] == "[" and offset + start < last:
                lines[n] = f"{line[:start]}\\{line[start:]}"
            offset += len(line) + 1  # in the paragraph as it was, where ``last`` was found
        paragraph = []
    return "\n".join(lines)
