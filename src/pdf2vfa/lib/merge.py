from dataclasses import dataclass
from typing import List

from .types import LabeledPage, Page, Row, RowLabel, SVGPath, SVGPathKind
from .utils import format_float

BARLINE_MERGE_TOLERANCE = 5.0
ROW_Y_TOLERANCE = 3.0


@dataclass()
class MergedChunk:
    text: str
    x1: float
    x2: float


@dataclass()
class MergedRow:
    page: int
    row: int
    baseline: float
    text: str
    chunks: List[MergedChunk]
    bars: List[float]
    double_bars: List[float]


def dedupe_bars(bar_xs: List[float]) -> List[float]:
    unique_bars: List[float] = []

    for x in sorted(bar_xs):
        if not unique_bars or x - unique_bars[-1] > BARLINE_MERGE_TOLERANCE:
            unique_bars.append(x)

    return unique_bars


def merge_chunks(
    row: Row, bar_xs: List[float], double_bar_xs: List[float]
) -> List[MergedChunk]:
    words = sorted(row.words, key=lambda word: word.box.x1)
    markers = [(x, "|") for x in dedupe_bars(bar_xs)]
    insert_before: dict[int, tuple[str, float]] = {}

    for x, marker in sorted(markers):
        index = next(
            (i for i, word in enumerate(words) if word.box.x1 >= x),
            None,
        )

        if index is not None:
            insert_before[index] = (marker, x)

    output: List[MergedChunk] = []

    for index, word in enumerate(words):
        inserted = insert_before.get(index)

        if inserted is not None:
            marker, x = inserted
            output.append(MergedChunk(marker, x, x))

        text = word.text.replace("|", "!")  # source medium accent -> Voxalfa medium
        output.append(MergedChunk(text, word.box.x1, word.box.x2))

    return output


def merge_row(
    row: Row, bar_xs: List[float], double_bar_xs: List[float] = []
) -> str:
    chunks = merge_chunks(row, bar_xs, double_bar_xs)
    return " ".join(chunk.text for chunk in chunks)


def merge_symbols(
    pages: List[Page],
    labeled_pages: List[LabeledPage],
    symbols: List[SVGPath],
) -> List[MergedRow]:
    result: List[MergedRow] = []

    for page, labeled in zip(pages, labeled_pages):
        bar_symbols = [
            symbol
            for symbol in symbols
            if symbol.page == page.id and symbol.kind == SVGPathKind.BARLINE
        ]
        double_bar_symbols = [
            symbol
            for symbol in symbols
            if symbol.page == page.id
            and symbol.kind == SVGPathKind.DOUBLE_BARLINE
        ]

        for row_index, (row, label) in enumerate(zip(page.rows, labeled.rows)):
            if label != RowLabel.SOLFA:
                continue

            row_bars = [
                bar.box.x1
                for bar in bar_symbols
                if bar.box.y1 - ROW_Y_TOLERANCE
                <= row.baseline
                <= bar.box.y2 + ROW_Y_TOLERANCE
            ]
            row_double_bars = [
                bar.box.x1
                for bar in double_bar_symbols
                if bar.box.y1 - ROW_Y_TOLERANCE
                <= row.baseline
                <= bar.box.y2 + ROW_Y_TOLERANCE
            ]

            double_bars = dedupe_bars(row_double_bars)
            bars = dedupe_bars(row_bars)
            chunks = merge_chunks(row, bars, double_bars)
            text = " ".join(chunk.text for chunk in chunks)

            result.append(
                MergedRow(
                    page.id,
                    row_index,
                    row.baseline,
                    text,
                    chunks,
                    bars,
                    double_bars,
                )
            )

    return result


def format_merged(rows: List[MergedRow]) -> str:
    buffer = ""
    last_page = None

    for row in rows:
        if row.page != last_page:
            page_index = row.page + 1
            buffer += f"{'\n' if last_page is not None else ''}>>>>>>>>> Page {page_index}\n\n"
            last_page = row.page

        buffer += f"[y={format_float(row.baseline)}] {row.text}\n"

    return buffer
