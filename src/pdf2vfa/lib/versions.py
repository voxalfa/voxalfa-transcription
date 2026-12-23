import re

from dataclasses import dataclass
from typing import Iterator, List, Optional, Tuple

from .types import LabeledPage, RowLabel, TextPage

VERSION_TAG_RE = re.compile(r"\((\d+)\)")


@dataclass()
class Version:
    page: int
    row: int
    number: int


def split_versions(
    text_pages: List[TextPage], labeled_pages: List[LabeledPage]
) -> List[Version]:
    versions = []

    for page, labeled in zip(text_pages, labeled_pages):
        for row_index, (text, label) in enumerate(zip(page.rows, labeled.rows)):
            if label != RowLabel.IDENTIFIER:
                continue

            match = VERSION_TAG_RE.search(text)

            if match:
                versions.append(Version(page.id, row_index, int(match.group(1))))

    if not versions:
        page_id = text_pages[0].id if text_pages else 0
        return [Version(page_id, 0, 1)]

    versions[0] = Version(text_pages[0].id, 0, versions[0].number)
    return versions


def version_rows(
    text_pages: List[TextPage],
    labeled_pages: List[LabeledPage],
    version: Version,
    next_version: Optional[Version],
) -> Iterator[Tuple[int, int, RowLabel, str]]:
    started = False

    for page, labeled in zip(text_pages, labeled_pages):
        for row_index, (text, label) in enumerate(zip(page.rows, labeled.rows)):
            position = (page.id, row_index)

            if position == (version.page, version.row):
                started = True

            if not started:
                continue

            if next_version and position == (next_version.page, next_version.row):
                return

            yield page.id, row_index, label, text


def slice_version(
    text_pages: List[TextPage],
    labeled_pages: List[LabeledPage],
    version: Version,
    next_version: Optional[Version],
) -> Tuple[TextPage, LabeledPage]:
    text_rows = []
    label_rows = []

    for _, _, label, text in version_rows(
        text_pages, labeled_pages, version, next_version
    ):
        text_rows.append(text)
        label_rows.append(label)

    return (
        TextPage(version.page, text_rows),
        LabeledPage(version.page, label_rows),
    )
