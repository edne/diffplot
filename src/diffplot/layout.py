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


NOTE = (
    "Card color = diff status (unlisted modules are present). "
    "Containers group modules by top-level directory."
)
EMPTY_NOTE = "No Python modules found under the scanned root."


def _card_height(card: model.Card) -> int:
    """A plain module card is fixed height; an expanded one grows with its symbols.

    Never shorter than a plain card, so a lightly-populated expanded card still reads as
    a card rather than a sliver.
    """
    if not card.symbols:
        return CARD_H
    return max(CARD_H, CARD_NAME_AREA + len(card.symbols) * SYMBOL_ROW_H + CARD_BOTTOM_PAD)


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


def _legend(content_bottom: int, width: int) -> tuple[list[LegendItem], int]:
    """Lay the status legend out in one row under the content."""
    legend_y = content_bottom + 28
    items: list[LegendItem] = []
    x = PAGE_PAD
    step = (width - 2 * PAGE_PAD) // len(model.LEGEND_ORDER)
    for i, status in enumerate(model.LEGEND_ORDER):
        swatch_x = x + i * step
        items.append(LegendItem(status=status, swatch_x=swatch_x, label_x=swatch_x + 21))
    return items, legend_y


def compute(diagram: model.Diagram) -> Layout:
    """Compute the full :class:`Layout` for a diagram."""
    containers = diagram.containers

    # Canvas width depends only on whether we have 1 or 2+ columns of containers.
    n_cols = min(CANVAS_COLS, max(1, len(containers)))
    width = PAGE_PAD * 2 + n_cols * CONTAINER_W + (n_cols - 1) * CONTAINER_GAP

    if not containers:
        legend, legend_y = _legend(TOP_OFFSET + 24, width)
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

    legend, legend_y = _legend(content_bottom, width)
    note_y = legend_y + 30
    return Layout(
        width=width,
        height=note_y + 16,
        title=diagram.title,
        subtitle=diagram.subtitle,
        containers=boxes,
        legend=legend,
        legend_y=legend_y,
        note=NOTE,
        note_y=note_y,
    )
