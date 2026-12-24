import base64
import io
import math
import re

from html.parser import HTMLParser
from typing import List

from PIL import Image

from .utils import format_float
from .types import Params, Point, SVGPath, Box, SVGPathKind

CURVE_STEPS = 10


def parse_matrix(transform: str):
    match = re.match(r"matrix\(([^)]+)\)", transform)

    if not match:
        return None

    try:
        values = [float(value) for value in match.group(1).split(",")]
    except ValueError:
        return None

    return values if len(values) == 6 else None


def analyze_image(href: str):
    if not href or ";base64," not in href:
        return None

    try:
        data = base64.b64decode(href.split(",", 1)[1])
        image = Image.open(io.BytesIO(data)).convert("L")
    except Exception:
        return None

    width, height = image.size
    pixels = image.load()
    spans = []
    left_edge = right_edge = None
    top_edge, bottom_edge = height, -1

    for x in range(width):
        ys = [y for y in range(height) if pixels[x, y] < 230]

        if not ys:
            spans.append(0)
            continue

        spans.append(ys[-1] - ys[0] + 1)

        if left_edge is None:
            left_edge = x

        right_edge = x
        top_edge = min(top_edge, ys[0])
        bottom_edge = max(bottom_edge, ys[-1])

    if left_edge is None:
        return None

    box = Box(left_edge, top_edge, right_edge, bottom_edge)
    span_quarter = max(1, width // 4)
    left = sum(spans[:span_quarter]) / span_quarter
    right = sum(spans[-span_quarter:]) / span_quarter
    high = max(left, right)
    low = min(left, right)

    is_hairpin = (
        width >= 24
        and width >= height * 2
        and high >= 4
        and high / max(low, 1) >= 2.5
    )

    if not is_hairpin:
        return SVGPathKind.REPEAT_BAR, None, box

    direction = "cresc" if right > left else "decresc"
    return SVGPathKind.HAIRPIN, direction, box


class SVGVisitor(HTMLParser):
    stack: List[str]
    paths: List[SVGPath]
    max_w: float
    max_h: float
    min_w: float
    min_h: float
    current_page: int
    params: Params

    def __init__(self, params) -> None:
        super().__init__()
        self.stack = []
        self.paths = []
        self.image_defs = {}
        self.image_uses = []
        self.max_w = 0
        self.max_h = 0
        self.min_w = math.inf
        self.min_h = math.inf
        self.current_page = 0
        self.params = params

    def handle_starttag(self, tag, attrs):
        attr_map = dict(attrs)

        if tag == "path" and self.stack[-1] != "g":
            d = attr_map.get("d")

            if d is not None:
                resolver = PathResolver(d)
                path = resolver.resolve_path(self.current_page)

                self.max_w = max(self.max_w, path.box.width())
                self.min_w = min(self.min_w, path.box.width())
                self.max_h = max(self.max_h, path.box.height())
                self.min_h = min(self.min_h, path.box.height())

                self.paths.append(path)
        elif tag == "image":
            image_id = attr_map.get("id")
            href = attr_map.get("xlink:href") or attr_map.get("href")
            info = analyze_image(href)

            if image_id and info is not None:
                self.image_defs[image_id] = info
        elif tag == "use":
            href = attr_map.get("xlink:href") or attr_map.get("href") or ""
            matrix = parse_matrix(attr_map.get("transform") or "")

            if href.startswith("#") and matrix is not None:
                a, _, _, d, e, f = matrix
                self.image_uses.append(
                    (self.current_page, href[1:], (a, d, e, f))
                )

        self.stack.append(tag)

    def handle_endtag(self, tag):
        self.stack.pop()

        if tag == "page":
            self.current_page += 1

    def resolve_symbols(self, svg: str):
        self.feed(svg)
        self.resolve_images()
        self.paths.sort(key=lambda p: (p.page, p.box.y1, p.box.x1))

        for path in self.paths:
            self.identify_symbol(path)

        self.merge_fermatas()

        return self.paths

    def resolve_images(self):
        for page, image_id, matrix in self.image_uses:
            info = self.image_defs.get(image_id)

            if info is None:
                continue

            kind, direction, bounds = info
            a, d, e, f = matrix
            box = Box(
                e + a * bounds.x1,
                f + d * bounds.y1,
                e + a * bounds.x2,
                f + d * bounds.y2,
            )

            self.paths.append(
                SVGPath(
                    page=page,
                    kind=kind,
                    box=box,
                    points=[],
                    curved=False,
                    direction=direction,
                )
            )

    # TODO: find a good classification method for identifying other symbols
    def identify_symbol(self, path: SVGPath):
        if path.kind in (SVGPathKind.HAIRPIN, SVGPathKind.REPEAT_BAR):
            return

        w = path.box.width()
        h = path.box.height()
        sw = self.params.stroke_width

        if path.curved and w > sw and h > 40:
            path.kind = SVGPathKind.CURLY
        elif path.curved and w > 8 and 3 < h < 15 and w > h:
            path.kind = SVGPathKind.FERMATA
        elif not path.curved and w <= sw + 2 and h > 10:
            if w > sw and h > 20:
                path.kind = SVGPathKind.DOUBLE_BARLINE
            elif w <= sw:
                path.kind = SVGPathKind.BARLINE
        elif not path.curved and w > 20 and h < sw:
            path.kind = SVGPathKind.UNDERLINE
        else:
            path.kind = SVGPathKind.UNKNOWN

    def merge_fermatas(self):
        result = []

        for path in self.paths:
            duplicate = any(
                path.kind == SVGPathKind.FERMATA
                and other.kind == SVGPathKind.FERMATA
                and abs(path.box.x1 - other.box.x1) < 5
                and abs(path.box.y1 - other.box.y1) < 5
                for other in result
            )

            if not duplicate:
                result.append(path)

        self.paths = result


class PathResolver:
    tokens: List[str]
    index: int
    pos: Point
    last_pos: Point
    points: List[Point]

    def __init__(self, d: str) -> None:
        self.tokens = d.split()
        self.index = 0
        self.pos = Point(0, 0)
        self.lasx_pos = Point(0, 0)
        self.box = Box(math.inf, math.inf, 0, 0)
        self.points = []

    def resolve_path(self, page: int) -> SVGPath:
        curved = False

        while self.index < len(self.tokens):
            match self.consume_token():
                case "M":
                    self.pos = self.get_point()
                    self.add_point(self.pos)
                case "L":
                    self.add_point(self.get_point())
                case "C":
                    curved = True
                    self.handle_curve()
                case "Z":
                    self.pos = self.last_pos
                case d:
                    # TODO: support more commands
                    raise Exception(f"unsupported directive: '{d}'")

        return SVGPath(
            page=page,
            kind=SVGPathKind.UNKNOWN,
            box=self.box,
            points=self.points,
            curved=curved,
        )

    def handle_curve(self):
        p0 = self.pos
        p1 = self.get_point()
        p2 = self.get_point()
        p3 = self.get_point()

        for i in range(0, CURVE_STEPS):
            t = i / CURVE_STEPS
            x = interpolate(t, p0.x, p1.x, p2.x, p3.x)
            y = interpolate(t, p0.y, p1.y, p2.y, p3.y)
            self.add_point(Point(x, y))

    def add_point(self, p: Point):
        self.box.x1 = min(p.x, self.box.x1)
        self.box.y1 = min(p.y, self.box.y1)
        self.box.x2 = max(p.x, self.box.x2)
        self.box.y2 = max(p.y, self.box.y2)
        self.points.append(p)
        self.last_pos = p

    def consume_token(self):
        token = self.tokens[self.index]
        self.index += 1
        return token

    def get_point(self):
        x = float(self.consume_token())
        y = float(self.consume_token())
        return Point(x, y)


# cubic bezier interpolation using Bernstein polynomial
def interpolate(t: float, p0: float, p1: float, p2: float, p3: float) -> float:
    r1 = -p0 * (t**3) + 3 * p0 * (t**2) - 3 * p0 * t + p0
    r2 = 3 * p1 * (t**3) - 6 * p1 * (t**2) + 3 * p1 * t
    r3 = -3 * p2 * (t**3) + 3 * p2 * (t**2)
    r4 = p3 * (t**3)

    return r1 + r2 + r3 + r4


def format_symbols(symbols: List[SVGPath]):
    buffer = ""

    for id, symbol in enumerate(symbols):
        box = symbol.box
        x1 = format_float(box.x1)
        y1 = format_float(box.y1)
        x2 = format_float(box.x2)
        y2 = format_float(box.y2)
        width = format_float(box.width())
        height = format_float(box.height())

        buffer += (
            f"[id={id}]"
            + f" page={symbol.page + 1} kind={symbol.kind} x1={x1} y1={y1} x2={x2} y2={y2}"
            + f" / width={width} height={height}"
            + f" ({len(symbol.points)} points, curved={symbol.curved})\n"
        )

    return buffer
