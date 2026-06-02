"""Turn a :class:`~diffplot.model.Diagram` into absolute pixel geometry.

Pure arithmetic, no I/O and no randomness — the same Diagram always yields the same
coordinates, which is what makes the rendered SVG byte-stable. Constants mirror the
advint-face reference SVG so output sits in the same visual language.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from . import model

# --- geometry constants (px) -------------------------------------------------
PAGE_PAD = 24
TOP_OFFSET = 78  # space reserved above the first container for title + subtitle
CARD_W = 216
CARD_H = 68
CARD_GAP = 8
CARD_COLS = 2
CONTAINER_PAD = 12
CONTAINER_HEADER = 38
CONTAINER_GAP = 24
CANVAS_COLS = 2
LEGEND_H = 60

# Expanded-card geometry (a module showing its symbols).
CARD_NAME_AREA = 30  # space above the first symbol row, for the module name
SYMBOL_ROW_H = 16
CARD_BOTTOM_PAD = 12
SYMBOL_WRAP = 28  # chars per symbol line before wrapping (room kept on the right for LOC)
SYMBOL_WRAP_METHOD = 24  # methods are indented, so slightly less room

# All containers share this width so canvas packing uses a uniform column grid.
CONTAINER_W = CARD_COLS * CARD_W + (CARD_COLS - 1) * CARD_GAP + 2 * CONTAINER_PAD  # 472


@dataclass
class CardBox:
    x: int
    y: int
    w: int
    h: int
    card: model.Card


@dataclass
class ContainerBox:
    x: int
    y: int
    w: int
    h: int
    container: model.Container
    cards: list[CardBox] = field(default_factory=list)


@dataclass
class LegendItem:
    status: str
    swatch_x: int
    label_x: int


@dataclass
class Edge:
    """A cubic-bezier import arrow. Leaves the source and enters the target orthogonally
    to the box side it touches; the tip lands slightly *inside* the target so the
    arrowhead reads clearly even when two boxes are close together."""

    x1: int
    y1: int
    cx1: int
    cy1: int
    cx2: int
    cy2: int
    x2: int
    y2: int
    kind: str  # "import" | "dangling"


# Legend pseudo-status for the impact marker (rendered as a glyph, not a swatch).
IMPACTED = "_impacted"


@dataclass
class Layout:
    width: int
    height: int
    title: str
    subtitle: str
    containers: list[ContainerBox]
    legend: list[LegendItem]
    legend_y: int
    note: str
    note_y: int
    empty_note: str = ""
    edges: list[Edge] = field(default_factory=list)


NOTE = (
    "Card color = diff status (unlisted modules are present). "
    "Containers group modules by top-level directory."
)
NOTE_IMPACT = (
    "Card color = diff status. ↯ = module impacted by an import toward a changed module "
    "(solid = direct, faint = transitive); arrow = import toward a changed module."
)
EMPTY_NOTE = "No Python modules found under the scanned root."


def _symbol_label(sym: model.Symbol) -> str:
    """Display label for a symbol: class → name + bases; function → name + signature;
    method → short name (no ``Class.`` prefix, it sits under its class) + signature."""
    if sym.kind == model.CLASS:
        return sym.qualname + sym.bases
    short = sym.qualname.rsplit(".", 1)[-1] if sym.kind == model.METHOD else sym.qualname
    return short + (sym.signature or "()")


def _split_label(label: str) -> list[str]:
    """Bracket-aware break points: after each top-level argument and before ``->``.
    A single type is never split internally (only between arguments)."""
    pieces: list[str] = []
    cur = ""
    depth = 0
    in_return = False
    i, n = 0, len(label)
    while i < n:
        c = label[i]
        if c in "([{":
            depth += 1
            cur += c
            i += 1
        elif c in ")]}":
            depth -= 1
            cur += c
            i += 1
        elif not in_return and depth == 1 and label[i : i + 2] == ", ":
            cur += ","
            pieces.append(cur)
            cur = ""
            i += 2
        elif depth == 0 and label[i : i + 4] == " -> ":
            if cur:
                pieces.append(cur)
            cur = "-> "
            in_return = True
            i += 4
        else:
            cur += c
            i += 1
    if cur:
        pieces.append(cur)
    return pieces


def symbol_lines(sym: model.Symbol) -> list[str]:
    """The symbol label wrapped to fit a card (no truncation). Shared by layout & render
    so heights and positions agree."""
    label = _symbol_label(sym)
    budget = SYMBOL_WRAP_METHOD if sym.kind == model.METHOD else SYMBOL_WRAP
    lines: list[str] = []
    line = ""
    for piece in _split_label(label):
        candidate = f"{line} {piece}".strip() if line else piece
        if line and len(candidate) > budget:
            lines.append(line)
            line = piece
        else:
            line = candidate
    if line:
        lines.append(line)
    return lines or [label]


def _card_height(card: model.Card) -> int:
    """A plain module card is fixed height; an expanded one grows with its (wrapped)
    symbol rows. Never shorter than a plain card. Expanded cards reserve an extra row for
    the metrics line; plain cards already have room for it."""
    if not card.symbols:
        return CARD_H
    total_lines = sum(len(symbol_lines(s)) for s in card.symbols)
    extra = SYMBOL_ROW_H if card.metrics else 0
    return max(CARD_H, CARD_NAME_AREA + total_lines * SYMBOL_ROW_H + extra + CARD_BOTTOM_PAD)


def _rows(cards: list[model.Card]) -> list[list[model.Card]]:
    return [cards[i : i + CARD_COLS] for i in range(0, len(cards), CARD_COLS)]


def _container_height(cards: list[model.Card]) -> int:
    if not cards:
        return CONTAINER_HEADER + CONTAINER_PAD
    rows = _rows(cards)
    body = sum(max(_card_height(c) for c in row) for row in rows)
    return CONTAINER_HEADER + body + (len(rows) - 1) * CARD_GAP + CONTAINER_PAD


def _place_cards(box_x: int, box_y: int, cards: list[model.Card]) -> list[CardBox]:
    """Two-column grid; rows may differ in height (row height = tallest card in it)."""
    boxes: list[CardBox] = []
    row_top = box_y + CONTAINER_HEADER
    for row in _rows(cards):
        for col, card in enumerate(row):
            cx = box_x + CONTAINER_PAD + col * (CARD_W + CARD_GAP)
            boxes.append(CardBox(x=cx, y=row_top, w=CARD_W, h=_card_height(card), card=card))
        row_top += max(_card_height(c) for c in row) + CARD_GAP
    return boxes


def _legend(content_bottom: int, width: int, has_impact: bool) -> tuple[list[LegendItem], int]:
    """Lay the status legend out in one row under the content.

    When ``has_impact`` is set, an extra entry for the import-impact marker is appended.
    """
    legend_y = content_bottom + 28
    statuses = list(model.LEGEND_ORDER) + ([IMPACTED] if has_impact else [])
    step = (width - 2 * PAGE_PAD) // len(statuses)
    items: list[LegendItem] = []
    for i, status in enumerate(statuses):
        swatch_x = PAGE_PAD + i * step
        items.append(LegendItem(status=status, swatch_x=swatch_x, label_x=swatch_x + 21))
    return items, legend_y


# How far the arrow tip lands inside the target box (≈ arrowhead size), so the head reads
# clearly instead of being squeezed into the inter-card gap.
EDGE_INSET = 7


def _border_point(
    box: "ContainerBox | CardBox", tx: float, ty: float
) -> tuple[int, int, int, int]:
    """Where the ray from ``box`` center toward (tx,ty) crosses the border, plus the
    outward unit normal of the side it crosses (so curves can attach orthogonally)."""
    cx, cy = box.x + box.w / 2, box.y + box.h / 2
    dx, dy = tx - cx, ty - cy
    if dx == 0 and dy == 0:
        return int(cx), int(cy), 0, 0
    sx = (box.w / 2) / abs(dx) if dx else float("inf")
    sy = (box.h / 2) / abs(dy) if dy else float("inf")
    s = min(sx, sy)
    px, py = cx + dx * s, cy + dy * s
    if sx <= sy:  # crossed a left/right side → horizontal normal
        return int(px), int(py), (1 if dx > 0 else -1), 0
    return int(px), int(py), 0, (1 if dy > 0 else -1)  # top/bottom side → vertical normal


def _edges(diagram: model.Diagram, cards: dict[str, CardBox]) -> list[Edge]:
    out: list[Edge] = []
    for importer, dep, kind in diagram.edges:
        bi, bd = cards.get(importer), cards.get(dep)
        if bi is None or bd is None:
            continue
        ci = (bi.x + bi.w / 2, bi.y + bi.h / 2)
        cd = (bd.x + bd.w / 2, bd.y + bd.h / 2)
        sx, sy, nsx, nsy = _border_point(bi, cd[0], cd[1])
        ex, ey, nex, ney = _border_point(bd, ci[0], ci[1])
        dist = ((ex - sx) ** 2 + (ey - sy) ** 2) ** 0.5
        # control-handle length: ~0.4·dist, capped, and never more than 0.6·dist so
        # short edges between adjacent boxes don't overshoot into a loop.
        d = min(max(dist * 0.4, 8.0), 50.0, dist * 0.6)
        cx1, cy1 = int(sx + nsx * d), int(sy + nsy * d)
        cx2, cy2 = int(ex + nex * d), int(ey + ney * d)
        tipx, tipy = int(ex - nex * EDGE_INSET), int(ey - ney * EDGE_INSET)
        out.append(Edge(sx, sy, cx1, cy1, cx2, cy2, tipx, tipy, kind))
    return out


def compute(diagram: model.Diagram) -> Layout:
    """Compute the full :class:`Layout` for a diagram."""
    containers = diagram.containers

    # Canvas width depends only on whether we have 1 or 2+ columns of containers.
    n_cols = min(CANVAS_COLS, max(1, len(containers)))
    width = PAGE_PAD * 2 + n_cols * CONTAINER_W + (n_cols - 1) * CONTAINER_GAP

    has_impact = bool(diagram.edges) or any(c.impact for cont in containers for c in cont.cards)

    if not containers:
        legend, legend_y = _legend(TOP_OFFSET + 24, width, has_impact)
        note_y = legend_y + 30
        return Layout(
            width=width,
            height=note_y + 16,
            title=diagram.title,
            subtitle=diagram.subtitle,
            containers=[],
            legend=legend,
            legend_y=legend_y,
            note=NOTE,
            note_y=note_y,
            empty_note=EMPTY_NOTE,
        )

    boxes: list[ContainerBox] = []
    row_y = TOP_OFFSET
    content_bottom = TOP_OFFSET
    for row_start in range(0, len(containers), CANVAS_COLS):
        row = containers[row_start : row_start + CANVAS_COLS]
        row_h = max(_container_height(c.cards) for c in row)
        for col, container in enumerate(row):
            box_x = PAGE_PAD + col * (CONTAINER_W + CONTAINER_GAP)
            h = _container_height(container.cards)
            box = ContainerBox(
                x=box_x,
                y=row_y,
                w=CONTAINER_W,
                h=h,
                container=container,
                cards=_place_cards(box_x, row_y, container.cards),
            )
            boxes.append(box)
        content_bottom = row_y + row_h
        row_y = content_bottom + CONTAINER_GAP

    card_boxes = {cb.card.rel_path: cb for box in boxes for cb in box.cards}
    edges = _edges(diagram, card_boxes)
    legend, legend_y = _legend(content_bottom, width, has_impact)
    note_y = legend_y + 30
    note = NOTE_IMPACT if has_impact else NOTE
    if any(not s.public for c in containers for card in c.cards for s in card.symbols):
        note += " Dimmed names = internal symbols."
    if any(card.metrics for c in containers for card in c.cards):
        note += " LOC = size (per module, or per symbol when expanded) · ↓ imported-by ↑ imports."
    return Layout(
        width=width,
        height=note_y + 16,
        title=diagram.title,
        subtitle=diagram.subtitle,
        containers=boxes,
        legend=legend,
        legend_y=legend_y,
        note=note,
        note_y=note_y,
        edges=edges,
    )
