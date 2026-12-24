from dataclasses import dataclass, field

from typing import List

from .merge import MergedChunk, MergedRow
from .types import SVGPath

NOTE_BASES = "drmfslt"
VARIATIONS = "ai"
ACCENTS = "|!:"
DIVIDERS = ".,"
PROLONGATIONS = "-–—"

UNDERLINE_Y_MIN = -2.0
UNDERLINE_Y_MAX = 8.0
UNDERLINE_X_TOLERANCE = 2.0


@dataclass()
class SolfaToken:
    kind: str
    text: str
    x1: float
    x2: float
    slur_open: bool = False
    slur_close: bool = False


@dataclass()
class Pulse:
    accent: str
    x: float = 0.0
    tokens: List[SolfaToken] = field(default_factory=list)
    accent_x: float = 0.0


@dataclass()
class SolfaRow:
    page: int
    row: int
    baseline: float
    pulses: List[Pulse]
    bars: List[float]
    double_bars: List[float]


def flatten_chunks(chunks: List[MergedChunk]):
    chars = []

    for chunk in chunks:
        length = max(len(chunk.text), 1)
        width = chunk.x2 - chunk.x1

        for index, char in enumerate(chunk.text):
            if char.isspace():
                continue

            x1 = chunk.x1 + width * index / length
            x2 = chunk.x1 + width * (index + 1) / length
            chars.append((char, x1, x2))

    return chars


def read_note(chars, index: int, allow_quarter: bool = False):
    start = index
    text = chars[index][0]
    index += 1

    if index < len(chars) and chars[index][0] in VARIATIONS:
        text += chars[index][0]
        index += 1

    up = 0

    while index < len(chars) and chars[index][0] == "'":
        up += 1
        index += 1

    down = 0

    while index < len(chars) and chars[index][0] == ",":
        if allow_quarter:
            if index + 1 < len(chars) and chars[index + 1][0] in NOTE_BASES:
                break

        down += 1
        index += 1

    if up:
        text += f"+{up}"
    elif down:
        text += f"-{down}"

    token = SolfaToken("note", text, chars[start][1], chars[index - 1][2])
    return token, index


def quarter_context(chars):
    allowed = [False] * len(chars)
    start = 0

    for end in range(len(chars) + 1):
        if end < len(chars) and chars[end][0] not in ACCENTS:
            continue

        notes = 0
        has_half = False

        for index in range(start, end):
            char = chars[index][0]

            if char in NOTE_BASES:
                notes += 1

            # ".," is a 3/4 divider, not a half division.
            if char == "." and (
                index + 1 == end or chars[index + 1][0] != ","
            ):
                has_half = True

        allow = has_half and notes >= 3

        for index in range(start, end):
            allowed[index] = allow

        start = end + 1

    return allowed


def pulse_accent(top: int, position: int) -> str:
    if top <= 0:
        return ":"

    position %= top

    if position == 0:
        return "|"

    group_size = 3 if top % 3 == 0 else 2

    if position % group_size == 0:
        return "!"

    return ":"


def parse_row(merged: MergedRow, underlines: List[SVGPath]) -> SolfaRow:
    chars = flatten_chunks(merged.chunks)
    boundaries = list(merged.bars) + list(merged.double_bars)

    if boundaries:
        limit = max(boundaries)
        allowed = set(NOTE_BASES + VARIATIONS + ACCENTS + DIVIDERS + PROLONGATIONS + "'")
        tail = [char for char in chars if char[1] > limit + 0.5]

        if tail and any(char[0] not in allowed for char in tail):
            chars = [char for char in chars if char[1] <= limit + 0.5]

    pulses: List[Pulse] = []
    current = None
    index = 0
    quarter_allowed = quarter_context(chars)

    while index < len(chars):
        char, x1, x2 = chars[index]

        if char in ACCENTS:
            if current is not None:
                pulses.append(current)

            current = Pulse(char, x1, [], x1)
            index += 1
            continue

        if char in NOTE_BASES:
            if current is None:
                current = Pulse("", x1, [], x1)

            token, index = read_note(chars, index, quarter_allowed[index])

            if not current.tokens:
                current.x = token.x1

            current.tokens.append(token)
            continue

        if char in DIVIDERS:
            if current is None:
                current = Pulse("", x1, [], x1)

            current.tokens.append(SolfaToken("divider", char, x1, x2))
            index += 1
            continue

        if char in PROLONGATIONS:
            if current is None:
                current = Pulse("", x1, [], x1)

            current.tokens.append(SolfaToken("prolong", "-", x1, x2))
            index += 1
            continue

        index += 1

    if current is not None:
        pulses.append(current)

    if pulses and pulses[-1].accent == "|" and not pulses[-1].tokens:
        pulses.pop()

    for pulse in pulses:
        dots = [
            token
            for token in pulse.tokens
            if token.kind == "divider" and token.text == "."
        ]

        has_quarter = any(
            token.kind == "divider" and token.text == ","
            for token in pulse.tokens
        )

        if len(dots) == 2 and not has_quarter:
            for token in dots:
                token.text = ","

        while pulse.tokens and pulse.tokens[-1].kind == "divider":
            pulse.tokens.pop()

    row = SolfaRow(
        merged.page,
        merged.row,
        merged.baseline,
        pulses,
        merged.bars,
        merged.double_bars,
    )
    bind_underlines(row, underlines)
    return row


def bind_underlines(row: SolfaRow, underlines: List[SVGPath]):
    notes = []

    for pulse in row.pulses:
        for token in pulse.tokens:
            if token.kind == "note":
                notes.append(token)

    for underline in underlines:
        delta_y = underline.box.y1 - row.baseline

        if not (UNDERLINE_Y_MIN <= delta_y <= UNDERLINE_Y_MAX):
            continue

        selected = [
            note
            for note in notes
            if note.x2 >= underline.box.x1 - UNDERLINE_X_TOLERANCE
            and note.x1 <= underline.box.x2 + UNDERLINE_X_TOLERANCE
        ]

        if not selected:
            continue

        selected[0].slur_open = True
        selected[-1].slur_close = True


def balance_slurs(pulses: List[Pulse]):
    notes = []

    for pulse in pulses:
        for token in pulse.tokens:
            if token.kind == "note":
                notes.append(token)

    if not notes:
        return

    active = None

    for index, note in enumerate(notes):
        if note.slur_open:
            if active is not None:
                notes[index - 1].slur_close = True

            active = note

        if note.slur_close:
            if active is None:
                notes[0].slur_open = True

            active = None

    if active is not None:
        notes[-1].slur_close = True


def format_pulses(pulses: List[Pulse]) -> str:
    balance_slurs(pulses)
    parts = []

    for pulse in pulses:
        parts.append(pulse.accent)

        for token in pulse.tokens:
            if token.kind == "note" and token.slur_open:
                parts.append("`")

            parts.append(token.text)

            if token.kind == "note" and token.slur_close:
                parts.append("`")

    return " ".join(parts)


def split_measures(pulses: List[Pulse]) -> List[List[Pulse]]:
    strong = [index for index, pulse in enumerate(pulses) if pulse.accent == "|"]

    if not strong:
        return [pulses] if pulses else []

    sections = []

    if strong[0] > 0:
        end = strong[1] if len(strong) > 1 else len(pulses)
        sections.append(pulses[:end])
        start_index = 1
    else:
        start_index = 0

    for index in range(start_index, len(strong)):
        start = strong[index]
        end = strong[index + 1] if index + 1 < len(strong) else len(pulses)
        sections.append(pulses[start:end])

    return sections
