import bisect
import re

from dataclasses import dataclass, field
from typing import List, Optional, Tuple

from .header import normalize_key, parse_tempo
from .types import (
    LabeledPage,
    RowLabel,
    SVGPathKind,
    SystemContext,
    TextPage,
)
from .versions import Version, version_rows

DYNAMICS = {"ppp", "pp", "p", "mp", "mf", "f", "ff", "fff", "sfz", "sf"}

TEMPO_MARKERS = {
    "rit": "rit",
    "ritard": "rit",
    "ritardando": "rit",
    "rall": "rall",
    "rallentando": "rall",
    "accel": "accel",
    "accelerando": "accel",
}

TIME_MARKER_RE = re.compile(r"(\d{1,2})\s*/\s*(\d{1,2})")
SEGNO_RE = re.compile(r"\$(\d*)")
JUMP_RE = re.compile(r"^D\.?\s*([CS])", re.I)
KEY_MARKER_RE = re.compile(r"^([A-G])\s*([b#])?$", re.I)
BPM_MARKER_RE = re.compile(r"^P\s*=\s*(\d+)$", re.I)
PROGRESSIVE_TEMPOS = {"rit", "rall", "accel"}


@dataclass()
class Marker:
    kind: str
    value: str
    index: int
    page: int
    x: float
    y: float


@dataclass()
class SectionParams:
    time: Optional[Tuple[int, int]] = None
    voices: Optional[List[int]] = None
    keys: List[Tuple[str, int]] = field(default_factory=list)
    tempos: List[Tuple[str, float, Optional[float]]] = field(default_factory=list)
    double_barlines: List[float] = field(default_factory=list)
    dynamics: List[Tuple[str, int]] = field(default_factory=list)
    marks: List[Tuple[str, int]] = field(default_factory=list)
    jumps: List[Tuple[str, int]] = field(default_factory=list)
    touches: List[Tuple[str, int]] = field(default_factory=list)


def format_index(value: float) -> str:
    if abs(value - round(value)) < 1e-4:
        return str(int(round(value)))

    return f"{value:.3f}".rstrip("0").rstrip(".")


def sort_unique(items):
    return sorted(set(items), key=lambda item: item[1])


def section_notes(note_positions, section_index: int):
    if note_positions is None or section_index >= len(note_positions):
        return []

    return note_positions[section_index]


def parse_marker(label, text: str, page: int, x: float, y: float):
    text = text.strip()

    if label == RowLabel.MARKER:
        match = TIME_MARKER_RE.fullmatch(text)

        if match:
            return Marker("time", f"{match.group(1)},{match.group(2)}", 0, page, x, y)

    match = SEGNO_RE.search(text)

    if match:
        index = int(match.group(1)) if match.group(1) else 0
        return Marker("mark", "S", index, page, x, y)

    match = JUMP_RE.match(text)

    if match:
        value = "DC" if match.group(1).upper() == "C" else "DS"
        return Marker("jump", value, 0, page, x, y)

    word = text.strip(".,;:…").lower()

    if word in TEMPO_MARKERS:
        return Marker("tempo", TEMPO_MARKERS[word], 0, page, x, y)

    dynamic = text.strip(".,;:")

    if dynamic in DYNAMICS:
        return Marker("dynamic", dynamic, 0, page, x, y)

    return None


def parse_key_markers(words, page: int, y: float) -> List[Marker]:
    markers = []
    items = sorted(words, key=lambda word: word.box.x1)
    index = 0

    while index + 2 < len(items):
        first = items[index].text.strip().lower()
        second = items[index + 1].text.strip().lower()

        if first not in ("do", "dô") or second != "dia":
            index += 1
            continue

        raw_key = items[index + 2].text.strip()
        match = KEY_MARKER_RE.match(raw_key)

        if not match:
            index += 1
            continue

        consumed = 3

        if not match.group(2) and index + 3 < len(items):
            accidental = items[index + 3].text.strip().lower()

            if accidental in ("b", "#"):
                raw_key += accidental
                consumed = 4

        key = normalize_key(raw_key)

        if key is None:
            index += 1
            continue

        markers.append(Marker("key", key, 0, page, items[index].box.x1, y))
        index += consumed

    return markers


def parse_tempo_markers(words, page: int, y: float) -> List[Marker]:
    items = sorted(words, key=lambda word: word.box.x1)
    bpm_markers = []

    for word in items:
        match = BPM_MARKER_RE.match(word.text.strip())

        if match:
            bpm_markers.append(
                Marker("tempo", match.group(1), 0, page, word.box.x1, y)
            )

    if bpm_markers:
        return bpm_markers

    for word in items:
        bpm = parse_tempo(word.text)

        if bpm is not None:
            return [Marker("tempo", str(bpm), 0, page, word.box.x1, y)]

    return []


def collect_markers(
    pages,
    text_pages: List[TextPage],
    labeled_pages: List[LabeledPage],
    version: Version,
    next_version: Optional[Version],
) -> List[Marker]:
    page_by_id = {page.id: page for page in pages}
    markers = []
    solfa_seen = False

    for page_id, row_index, label, _ in version_rows(
        text_pages, labeled_pages, version, next_version
    ):
        if label == RowLabel.SOLFA:
            solfa_seen = True
            continue
        if label not in (RowLabel.MARKER, RowLabel.META):
            continue

        page = page_by_id.get(page_id)

        if page is None or row_index >= len(page.rows):
            continue

        row = page.rows[row_index]
        markers.extend(parse_key_markers(row.words, page_id, row.baseline))

        if solfa_seen:
            markers.extend(parse_tempo_markers(row.words, page_id, row.baseline))

        for word in sorted(row.words, key=lambda item: item.box.x1):
            marker = parse_marker(
                label, word.text, page_id, word.box.x1, row.baseline
            )

            if marker is not None:
                markers.append(marker)

    return markers


def collect_touch_markers(symbols):
    markers = []

    for symbol in symbols:
        if symbol.kind != SVGPathKind.FERMATA:
            continue

        x = (symbol.box.x1 + symbol.box.x2) / 2
        y = (symbol.box.y1 + symbol.box.y2) / 2
        markers.append(Marker("touch", "fermata", 0, symbol.page, x, y))

    return markers


def closest_context(marker: Marker, contexts: List[SystemContext]):
    candidates = [
        context for context in contexts if context.page == marker.page
    ]

    if not candidates:
        return None

    return min(
        candidates,
        key=lambda context: min(
            abs(marker.y - baseline) for baseline in context.baselines
        ),
    )


def local_bar_index(bars: List[float], x: float, measure_count: int) -> int:
    if len(bars) < 2 or x < bars[0]:
        return 0

    index = bisect.bisect_right(bars, x) - 1
    return min(max(index, 0), measure_count - 1)


def locate_marker(
    marker: Marker,
    contexts: List[SystemContext],
    pulse_positions,
    note_positions=None,
):
    context = closest_context(marker, contexts)

    if context is None:
        return None

    local_index = local_bar_index(
        context.bars, marker.x, context.measure_count
    )
    section_index = context.start_section + local_index

    if marker.kind == "key":
        return section_index, 0

    if marker.kind == "tempo" and note_positions is not None:
        notes = section_notes(note_positions, section_index)

        if not notes:
            return section_index, 0

        _, note_index = min(notes, key=lambda item: abs(item[0] - marker.x))
        return section_index, note_index

    positions = (
        pulse_positions[section_index]
        if section_index < len(pulse_positions)
        else []
    )

    if positions:
        note_index = min(
            range(len(positions)),
            key=lambda index: abs(positions[index] - marker.x),
        )
    else:
        note_index = 0

    return section_index, note_index


def jump_value(marker: Marker, current_segno: int, segno_indices: List[int]) -> str:
    if marker.value != "DS":
        return marker.value

    target = current_segno

    if target == 0:
        nonzero = [index for index in segno_indices if index > 0]

        if len(nonzero) == 1:
            target = nonzero[0]

    return f"DS{target}" if target else "DS"


def bind_markers(
    markers: List[Marker],
    contexts: List[SystemContext],
    pulse_positions,
    initial_key: Optional[str] = None,
    note_positions=None,
):
    params = {}
    current_segno = 0
    current_key = initial_key
    segno_indices = sorted({marker.index for marker in markers if marker.kind == "mark"})

    for marker in markers:
        if marker.kind == "time":
            continue

        if marker.kind == "mark":
            current_segno = marker.index

        if marker.kind == "key":
            if marker.value == current_key:
                continue

            current_key = marker.value

        location = locate_marker(
            marker, contexts, pulse_positions, note_positions
        )

        if location is None:
            continue

        section_index, note_index = location
        section_params = params.setdefault(section_index, SectionParams())

        if marker.kind == "key":
            section_params.keys.append((marker.value, 0))
        elif marker.kind == "tempo":
            notes = section_notes(note_positions, section_index)
            end_index = (
                notes[-1][1]
                if marker.value in PROGRESSIVE_TEMPOS and notes
                else None
            )
            section_params.tempos.append((marker.value, note_index, end_index))
        elif marker.kind == "dynamic":
            section_params.dynamics.append((marker.value, note_index))
        elif marker.kind == "mark":
            name = f"S{marker.index}" if marker.index else "S"
            section_params.marks.append((name, note_index))
        elif marker.kind == "jump":
            value = jump_value(marker, current_segno, segno_indices)
            section_params.jumps.append((value, note_index))
        elif marker.kind == "touch":
            section_params.touches.append((marker.value, note_index))

    for section_params in params.values():
        section_params.keys = sort_unique(section_params.keys)
        section_params.tempos = sort_unique(section_params.tempos)
        section_params.dynamics = sort_unique(section_params.dynamics)
        section_params.marks = sort_unique(section_params.marks)
        section_params.jumps = sort_unique(section_params.jumps)
        section_params.touches = sort_unique(section_params.touches)

    return params


def format_section_params(params: SectionParams) -> str:
    parts = []

    if params.time:
        parts.append(f"time={{{params.time[0]},{params.time[1]}}}")

    if params.voices:
        items = ",".join(str(index) for index in params.voices)
        parts.append(f"voices={{{items}}}")

    if params.keys:
        items = ", ".join(
            key if index == 0 else f"{key}:{format_index(index)}"
            for key, index in sorted(params.keys, key=lambda item: item[1])
        )
        parts.append(f"key={{{items}}}")

    if params.tempos:
        items = []

        for name, start, end in params.tempos:
            if end is None:
                item = name if start == 0 else f"{name}:{format_index(start)}"
            else:
                item = f"{name}:{format_index(start)}..{format_index(end)}"

            items.append(item)

        parts.append(f"tempo={{{', '.join(items)}}}")

    if params.double_barlines:
        items = ", ".join(
            f"double:{format_index(index)}"
            for index in sorted(params.double_barlines)
        )
        parts.append(f"barline={{{items}}}")

    if params.dynamics:
        items = ", ".join(f"{name}:{index}" for name, index in params.dynamics)
        parts.append(f"dynamics={{{items}}}")

    if params.marks:
        items = ", ".join(f"{name}:{index}" for name, index in params.marks)
        parts.append(f"mark={{{items}}}")

    if params.jumps:
        items = ", ".join(f"{name}:{index}" for name, index in params.jumps)
        parts.append(f"jump={{{items}}}")

    if params.touches:
        items = ", ".join(f"{name}:{index}" for name, index in params.touches)
        parts.append(f"touches={{{items}}}")

    return " | ".join(parts)
