import bisect
import re

from dataclasses import dataclass, field
from typing import List, Optional, Tuple

from .types import (
    LabeledPage,
    RowLabel,
    SVGPathKind,
    SystemContext,
    TextPage,
)
from .versions import Version, version_rows

DYNAMICS = {"ppp", "pp", "p", "mp", "mf", "f", "ff", "fff", "sfz", "sf"}
TIME_MARKER_RE = re.compile(r"(\d{1,2})\s*/\s*(\d{1,2})")
SEGNO_RE = re.compile(r"\$(\d*)")
JUMP_RE = re.compile(r"^D\.?\s*([CS])", re.I)


@dataclass()
class Marker:
    kind: str
    value: str
    index: int
    page: int
    x: float
    y: float
    last_section: bool = False


@dataclass()
class SectionParams:
    time: Optional[Tuple[int, int]] = None
    voices: Optional[List[int]] = None
    double_barlines: List[float] = field(default_factory=list)
    dynamics: List[Tuple[str, int]] = field(default_factory=list)
    marks: List[Tuple[str, int]] = field(default_factory=list)
    jumps: List[Tuple[str, int]] = field(default_factory=list)
    touches: List[Tuple[str, int]] = field(default_factory=list)


def format_index(value: float) -> str:
    if abs(value - round(value)) < 1e-4:
        return str(int(round(value)))

    return f"{value:.3f}".rstrip("0").rstrip(".")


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
        return Marker("jump", value, 0, page, x, y, label == RowLabel.META)

    dynamic = text.strip(".,;:")

    if dynamic in DYNAMICS:
        return Marker("dynamic", dynamic, 0, page, x, y)

    return None


def collect_markers(
    pages,
    text_pages: List[TextPage],
    labeled_pages: List[LabeledPage],
    version: Version,
    next_version: Optional[Version],
) -> List[Marker]:
    page_by_id = {page.id: page for page in pages}
    markers = []

    for page_id, row_index, label, _ in version_rows(
        text_pages, labeled_pages, version, next_version
    ):
        if label not in (RowLabel.MARKER, RowLabel.META):
            continue

        page = page_by_id.get(page_id)

        if page is None or row_index >= len(page.rows):
            continue

        row = page.rows[row_index]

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
):
    if marker.last_section:
        if not pulse_positions:
            return None

        section_index = len(pulse_positions) - 1
        positions = pulse_positions[section_index]
        return section_index, len(positions) - 1 if positions else 0

    context = closest_context(marker, contexts)

    if context is None:
        return None

    local_index = local_bar_index(
        context.bars, marker.x, context.measure_count
    )
    section_index = context.start_section + local_index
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
):
    params = {}
    current_segno = 0
    segno_indices = sorted({marker.index for marker in markers if marker.kind == "mark"})

    for marker in markers:
        if marker.kind == "time":
            continue

        if marker.kind == "mark":
            current_segno = marker.index

        location = locate_marker(marker, contexts, pulse_positions)

        if location is None:
            continue

        section_index, note_index = location
        section_params = params.setdefault(section_index, SectionParams())

        if marker.kind == "dynamic":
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
        section_params.dynamics = sorted(
            set(section_params.dynamics), key=lambda item: item[1]
        )
        section_params.marks = sorted(
            set(section_params.marks), key=lambda item: item[1]
        )
        section_params.jumps = sorted(
            set(section_params.jumps), key=lambda item: item[1]
        )
        section_params.touches = sorted(
            set(section_params.touches), key=lambda item: item[1]
        )

    return params


def format_section_params(params: SectionParams) -> str:
    parts = []

    if params.time:
        parts.append(f"time={{{params.time[0]},{params.time[1]}}}")

    if params.voices:
        items = ",".join(str(index) for index in params.voices)
        parts.append(f"voices={{{items}}}")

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
