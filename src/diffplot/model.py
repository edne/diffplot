"""Core data model: statuses, the visual style table, and the diagram tree.

Everything here is plain data — no I/O, no layout math. ``scan`` and ``overlay`` build
a :class:`Diagram` out of these types; ``layout`` and ``render`` consume it.
"""
from __future__ import annotations

from dataclasses import dataclass, field


# --- diff statuses -----------------------------------------------------------
# A node is `present` unless the manifest says otherwise.
PRESENT = "present"
ADD = "add"
REMOVE = "remove"
MODIFY = "modify"

# Sorted so error messages and any iteration are deterministic.
VALID_STATUSES = ("add", "modify", "present", "remove")

# --- node kinds --------------------------------------------------------------
PACKAGE = "package"
MODULE = "module"

# --- symbol kinds ------------------------------------------------------------
FUNCTION = "function"
CLASS = "class"
METHOD = "method"
CALLABLE_KINDS = (FUNCTION, METHOD)


@dataclass(frozen=True)
class Style:
    """Visual encoding for one diff status (light theme, matches the reference SVGs)."""

    fill: str
    stroke: str
    name_fill: str
    note_fill: str
    glyph: str
    dashed: bool


# Palette lifted from the advint-face reference SVGs. `−` is U+2212 (minus sign),
# not a hyphen, so it lines up visually with `+`.
STYLE: dict[str, Style] = {
    PRESENT: Style("#cffafe", "#0891b2", "#0f172a", "#475569", "✓", False),
    ADD: Style("#d1fae5", "#059669", "#065f46", "#047857", "+", False),
    REMOVE: Style("#fef2f2", "#e11d48", "#9f1239", "#be123c", "−", True),
    MODIFY: Style("#fffbeb", "#d97706", "#92400e", "#b45309", "~", True),
}

# Fixed legend order — never derived from data, so the legend is stable.
LEGEND_ORDER = (PRESENT, ADD, MODIFY, REMOVE)

LEGEND_LABEL = {
    PRESENT: "present",
    ADD: "add",
    MODIFY: "modify",
    REMOVE: "remove",
}


@dataclass
class Symbol:
    """A class, function, or method shown as a row inside an expanded module card.

    The display label is derived (by the renderer) from ``qualname`` + ``kind`` +
    ``signature``: a class shows its bare name, a function its name + signature, a method
    is indented and shows its short name (without the ``Class.`` prefix) + signature.
    """

    qualname: str  # match key, e.g. "Client.run" / "foo" / "Foo"
    kind: str  # FUNCTION | CLASS | METHOD
    status: str  # present | add | remove | modify
    signature: str = ""  # e.g. "(self, x: int) -> bool"; empty for classes / declared
    bases: str = ""  # for classes, e.g. "(BaseModel, Mixin)"; empty otherwise
    public: bool = True  # part of the module's public API (vs internal / underscore)
    loc: int = 0  # lines of code (AST span); 0 for declared symbols (no source)


@dataclass
class Card:
    """One module inside a container.

    ``name`` is the display label (relative to the container root, e.g. ``sub/io.py``).
    ``rel_path`` is the full path from the scan root and is the determinism sort key.
    A card with a non-empty ``symbols`` list is rendered *expanded*: its module name on
    top and one colored row per symbol below.
    """

    name: str
    rel_path: str
    status: str
    note: str = ""
    symbols: list[Symbol] = field(default_factory=list)
    # 0 = not impacted; 1 = direct importer of a changed module; >=2 = transitive.
    impact: int = 0
    # Quantitative metrics (shown only on changed/impacted modules).
    metrics: bool = False  # whether to render the metrics line
    fan_in: int = 0  # internal modules importing this one
    fan_out: int = 0  # internal modules this one imports
    loc: int = 0  # physical lines of code


@dataclass
class Container:
    """One top-level directory (or the synthetic root-modules bucket)."""

    name: str
    cards: list[Card] = field(default_factory=list)
    # `status` colors the container border. A container is `add` only when the whole
    # top-level package is being introduced; otherwise it stays neutral (`present`).
    status: str = PRESENT


@dataclass
class Diagram:
    """The whole picture: a title, a subtitle, the ordered containers, and import edges.

    ``edges`` are ``(importer_rel, imported_rel, kind)`` triples for 1-hop import arrows
    drawn toward changed modules; ``kind`` is ``"import"`` or ``"dangling"`` (a surviving
    module importing a removed one).
    """

    title: str
    subtitle: str
    containers: list[Container] = field(default_factory=list)
    edges: list[tuple[str, str, str]] = field(default_factory=list)
