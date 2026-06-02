"""Turn a :class:`~diffplot.model.Diagram` into absolute pixel geometry.

Pure arithmetic, no I/O and no randomness — the same Diagram always yields the same
coordinates, which is what makes the rendered SVG byte-stable. Constants mirror the
advint-face reference SVG so output sits in the same visual language.
"""
from __future__ import annotations

import math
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


def _container_height(n_cards: int) -> int:
    if n_cards == 0:
        return CONTAINER_HEADER + CONTAINER_PAD
    rows = math.ceil(n_cards / CARD_COLS)
    return CONTAINER_HEADER + rows * CARD_H + (rows - 1) * CARD_GAP + CONTAINER_PAD


def _place_cards(box_x: int, box_y: int, cards: list[model.Card]) -> list[CardBox]:
    boxes: list[CardBox] = []
    for i, card in enumerate(cards):
        row, col = divmod(i, CARD_COLS)
        cx = box_x + CONTAINER_PAD + col * (CARD_W + CARD_GAP)
        cy = box_y + CONTAINER_HEADER + row * (CARD_H + CARD_GAP)
        boxes.append(CardBox(x=cx, y=cy, w=CARD_W, h=CARD_H, card=card))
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
        row_h = max(_container_height(len(c.cards)) for c in row)
        for col, container in enumerate(row):
            box_x = PAGE_PAD + col * (CONTAINER_W + CONTAINER_GAP)
            h = _container_height(len(container.cards))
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
