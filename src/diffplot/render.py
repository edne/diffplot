"""Serialize a :class:`~diffplot.layout.Layout` to an SVG string.

XML is built with explicit escaping (:mod:`xml.sax.saxutils`) and the finished document
is validated by parsing it back with :mod:`xml.dom.minidom`, so a malformed result is
caught before it ever reaches disk. Output is one element per line and fully
deterministic — no timestamps, no float coordinates.
"""
from __future__ import annotations

import xml.dom.minidom as minidom
from xml.sax.saxutils import escape, quoteattr

from . import layout as layout_mod
from . import model

FONT = "ui-sans-serif, system-ui, sans-serif"

# Container chrome by status. Present containers are neutral slate; an all-added
# top-level package gets a solid green border — matching the `add` card style and the
# legend (dashing is reserved for the modify/remove card statuses, so a dashed
# container border would imply a convention the legend never explains).
CONTAINER_CHROME = {
    model.PRESENT: ("#f8fafc", "#64748b", "#334155", False),
    model.ADD: ("#f0fdf4", "#059669", "#065f46", False),
}

NAME_BUDGET = 28  # chars that fit on a card's title line
NOTE_BUDGET = 38  # chars that fit on a card's note line
TITLE_BUDGET = 56  # chars on a container header

# Arrow markers for import edges (slate) and dangling edges toward a removed module (rose).
DEFS = (
    '<defs>'
    '<marker id="imp" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" '
    'orient="auto-start-reverse"><path d="M0,0 L10,5 L0,10 z" fill="#94a3b8"/></marker>'
    '<marker id="dng" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" '
    'orient="auto-start-reverse"><path d="M0,0 L10,5 L0,10 z" fill="#e11d48"/></marker>'
    '</defs>'
)


def _attrs(pairs: dict[str, object]) -> str:
    return "".join(f" {k}={quoteattr(str(v))}" for k, v in pairs.items())


def _el(tag: str, pairs: dict[str, object], text: str | None = None) -> str:
    if text is None:
        return f"<{tag}{_attrs(pairs)}/>"
    return f"<{tag}{_attrs(pairs)}>{escape(text)}</{tag}>"


def _truncate(text: str, budget: int, keep_tail: bool = False) -> str:
    if len(text) <= budget:
        return text
    if keep_tail:  # preserve the filename end of a path
        return "…" + text[-(budget - 1) :]
    return text[: budget - 1] + "…"


def _dash(dashed: bool) -> dict[str, object]:
    return {"stroke-dasharray": "6 4"} if dashed else {}


def _card_svg(box: layout_mod.CardBox, loc_bold_cut: int | None) -> list[str]:
    card = box.card
    style = model.STYLE[card.status]
    lines = [
        _el(
            "rect",
            {
                "x": box.x, "y": box.y, "width": box.w, "height": box.h, "rx": 8,
                "fill": style.fill, "stroke": style.stroke, "stroke-width": 1.4,
                **_dash(style.dashed),
            },
        ),
        _el(
            "text",
            {
                "x": box.x + 12, "y": box.y + 22, "font-size": 11.5,
                "font-weight": 700, "fill": style.name_fill,
            },
            f"{style.glyph} {_truncate(card.name, NAME_BUDGET, keep_tail=True)}",
        ),
    ]
    if card.impact:
        lines.append(
            _el(
                "text",
                {
                    "x": box.x + box.w - 8, "y": box.y + 18, "text-anchor": "end",
                    "font-size": 12, "fill": "#475569" if card.impact == 1 else "#94a3b8",
                },
                "↯",
            )
        )
    if card.symbols:
        line_no = 0
        for sym in card.symbols:
            sym_style = model.STYLE[sym.status]
            base = box.x + 14 + (14 if sym.kind == model.METHOD else 0)  # methods sit under their class
            # glyph color = diff status; name color = visibility (internal symbols dimmed)
            name_fill = sym_style.name_fill if sym.public else "#94a3b8"
            for j, text in enumerate(layout_mod.symbol_lines(sym)):
                sy = box.y + layout_mod.CARD_NAME_AREA + line_no * layout_mod.SYMBOL_ROW_H + 11
                if j == 0:
                    lines.append(
                        _el("text", {"x": base, "y": sy, "font-size": 9.5, "fill": sym_style.name_fill}, sym_style.glyph)
                    )
                    lines.append(
                        _el("text", {"x": base + 11, "y": sy, "font-size": 9.5, "fill": name_fill}, text)
                    )
                    if card.metrics and sym.loc:  # per-symbol size, right-aligned
                        big = loc_bold_cut is not None and sym.loc >= loc_bold_cut
                        attrs = {
                            "x": box.x + box.w - 12, "y": sy, "text-anchor": "end",
                            "font-size": 8.5, "fill": "#475569" if big else "#94a3b8",
                        }
                        if big:  # the larger changed symbols stand out
                            attrs["font-weight"] = 700
                        lines.append(_el("text", attrs, str(sym.loc)))
                else:  # continuation line: no glyph, indented past it
                    lines.append(
                        _el("text", {"x": base + 12, "y": sy, "font-size": 9.5, "fill": name_fill}, text)
                    )
                line_no += 1
    elif card.note:
        lines.append(
            _el(
                "text",
                {"x": box.x + 12, "y": box.y + 40, "font-size": 9, "fill": style.note_fill},
                _truncate(card.note, NOTE_BUDGET),
            )
        )
    if card.metrics:  # module coupling bottom-right; module LOC bottom-left only when not expanded
        my = box.y + box.h - 10
        if not card.symbols:  # expanded cards show LOC per symbol instead
            lines.append(
                _el(
                    "text",
                    {"x": box.x + 12, "y": my, "font-size": 8.5, "fill": "#64748b"},
                    f"{card.loc} LOC",
                )
            )
        lines.append(
            _el(
                "text",
                {"x": box.x + box.w - 12, "y": my, "text-anchor": "end", "font-size": 8.5, "fill": "#64748b"},
                f"↓{card.fan_in} ↑{card.fan_out}",
            )
        )
    return lines


def _container_svg(box: layout_mod.ContainerBox, loc_bold_cut: int | None) -> list[str]:
    fill, stroke, title_fill, dashed = CONTAINER_CHROME[box.container.status]
    label = "(root)" if box.container.name == "." else box.container.name
    if box.container.status == model.ADD:
        label = f"+ {label}"
    lines = [
        _el(
            "rect",
            {
                "x": box.x, "y": box.y, "width": box.w, "height": box.h, "rx": 11,
                "fill": fill, "stroke": stroke, "stroke-width": 1.6, **_dash(dashed),
            },
        ),
        _el(
            "text",
            {"x": box.x + 16, "y": box.y + 24, "font-size": 13, "font-weight": 700, "fill": title_fill},
            _truncate(label, TITLE_BUDGET),
        ),
    ]
    for card_box in box.cards:
        lines.extend(_card_svg(card_box, loc_bold_cut))
    return lines


def _edge_svg(edge: layout_mod.Edge) -> str:
    stroke = "#94a3b8" if edge.kind == "import" else "#e11d48"
    marker = "imp" if edge.kind == "import" else "dng"
    return _el(
        "path",
        {
            "d": (
                f"M {edge.x1} {edge.y1} C {edge.cx1} {edge.cy1} "
                f"{edge.cx2} {edge.cy2} {edge.x2} {edge.y2}"
            ),
            "fill": "none", "stroke": stroke, "stroke-width": 1.3,
            "stroke-dasharray": "5 3", "marker-end": f"url(#{marker})",
        },
    )


def _legend_svg(lay: layout_mod.Layout) -> list[str]:
    lines: list[str] = []
    for item in lay.legend:
        if item.status == layout_mod.IMPACTED:
            lines.append(
                _el(
                    "text",
                    {"x": item.swatch_x, "y": lay.legend_y, "font-size": 11, "font-weight": 700, "fill": "#475569"},
                    "↯",
                )
            )
            lines.append(
                _el(
                    "text",
                    {"x": item.label_x, "y": lay.legend_y, "font-size": 11, "fill": "#334155"},
                    "impatto import",
                )
            )
            continue
        style = model.STYLE[item.status]
        lines.append(
            _el(
                "rect",
                {
                    "x": item.swatch_x, "y": lay.legend_y - 11, "width": 15, "height": 13,
                    "rx": 3, "fill": style.fill, "stroke": style.stroke, **_dash(style.dashed),
                },
            )
        )
        lines.append(
            _el(
                "text",
                {"x": item.label_x, "y": lay.legend_y, "font-size": 11, "fill": "#334155"},
                f"{style.glyph} {model.LEGEND_LABEL[item.status]}",
            )
        )
    return lines


def render(lay: layout_mod.Layout, validate: bool = True) -> str:
    """Render ``lay`` to an SVG string (trailing newline included).

    With ``validate`` (default) the result is parsed back as XML and any malformity
    raises before the string is returned.
    """
    body: list[str] = [
        DEFS,
        _el(
            "rect",
            {"x": 0, "y": 0, "width": lay.width, "height": lay.height, "fill": "#ffffff"},
        ),
        _el(
            "text",
            {
                "x": lay.width // 2, "y": 30, "text-anchor": "middle",
                "font-size": 20, "font-weight": 700, "fill": "#0f172a",
            },
            lay.title,
        ),
        _el(
            "text",
            {
                "x": lay.width // 2, "y": 50, "text-anchor": "middle",
                "font-size": 12.5, "fill": "#64748b",
            },
            lay.subtitle,
        ),
    ]
    if lay.empty_note:
        body.append(
            _el(
                "text",
                {
                    "x": lay.width // 2, "y": layout_mod.TOP_OFFSET + 10,
                    "text-anchor": "middle", "font-size": 12, "fill": "#94a3b8",
                },
                lay.empty_note,
            )
        )
    # bold the LOC of the larger changed symbols (≥60% of the largest shown, min 20)
    sym_locs = [s.loc for box in lay.containers for cb in box.cards for s in cb.card.symbols if s.loc]
    max_loc = max(sym_locs, default=0)
    loc_bold_cut = max(20, -(-max_loc * 3 // 5)) if max_loc else None

    for box in lay.containers:
        body.extend(_container_svg(box, loc_bold_cut))
    for edge in lay.edges:  # arrows on top of cards so the heads stay visible
        body.append(_edge_svg(edge))
    body.extend(_legend_svg(lay))
    body.append(
        _el(
            "text",
            {"x": layout_mod.PAGE_PAD, "y": lay.note_y, "font-size": 10.5, "fill": "#475569"},
            lay.note,
        )
    )

    open_tag = (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{lay.width}" '
        f'height="{lay.height}" viewBox="0 0 {lay.width} {lay.height}" '
        f'font-family={quoteattr(FONT)}>'
    )
    svg = "\n".join([open_tag, *(f"  {line}" for line in body), "</svg>"]) + "\n"
    if validate:
        validate_svg(svg)  # fail loudly on any construction bug
    return svg


def validate_svg(svg: str) -> None:
    """Raise if ``svg`` is not well-formed XML."""
    minidom.parseString(svg)
