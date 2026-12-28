"""Colour rules: what a column's `fill` (background) and `ink` (text) formulas answer, as colours.

A rule is a formula like any other, `SI([Taux] < 0,95; "Red"; "Lime")`, worked out on each line shown. What it
answers comes from data: only a name of the list below or a `#RRGGBB` ever reaches a page or a workbook, always
as `#rrggbb`. Anything else is no colour. So are white and « Transparent »: the table keeps its own background.
"""

from __future__ import annotations

import re
from functools import lru_cache

RULES = ("fill", "ink")

_NAMES = dict(p.split(":") for p in """
aliceblue:f0f8ff antiquewhite:faebd7 aqua:00ffff aquamarine:7fffd4 azure:f0ffff beige:f5f5dc bisque:ffe4c4 black:000000
blanchedalmond:ffebcd blue:0000ff blueviolet:8a2be2 brown:a52a2a burlywood:deb887 cadetblue:5f9ea0 chartreuse:7fff00
chocolate:d2691e coral:ff7f50 cornflowerblue:6495ed cornsilk:fff8dc crimson:dc143c cyan:00ffff darkblue:00008b
darkcyan:008b8b darkgoldenrod:b8860b darkgray:a9a9a9 darkgrey:a9a9a9 darkgreen:006400 darkkhaki:bdb76b
darkmagenta:8b008b darkolivegreen:556b2f darkorange:ff8c00 darkorchid:9932cc darkred:8b0000 darksalmon:e9967a
darkseagreen:8fbc8f darkslateblue:483d8b darkslategray:2f4f4f darkslategrey:2f4f4f darkturquoise:00ced1
darkviolet:9400d3 deeppink:ff1493 deepskyblue:00bfff dimgray:696969 dimgrey:696969 dodgerblue:1e90ff
firebrick:b22222 floralwhite:fffaf0 forestgreen:228b22 fuchsia:ff00ff gainsboro:dcdcdc ghostwhite:f8f8ff gold:ffd700
goldenrod:daa520 gray:808080 grey:808080 green:008000 greenyellow:adff2f honeydew:f0fff0 hotpink:ff69b4
indianred:cd5c5c indigo:4b0082 ivory:fffff0 khaki:f0e68c lavender:e6e6fa lavenderblush:fff0f5 lawngreen:7cfc00
lemonchiffon:fffacd lightblue:add8e6 lightcoral:f08080 lightcyan:e0ffff lightgoldenrodyellow:fafad2
lightgray:d3d3d3 lightgrey:d3d3d3 lightgreen:90ee90 lightpink:ffb6c1 lightsalmon:ffa07a lightseagreen:20b2aa
lightskyblue:87cefa lightslategray:778899 lightslategrey:778899 lightsteelblue:b0c4de lightyellow:ffffe0 lime:00ff00
limegreen:32cd32 linen:faf0e6 magenta:ff00ff maroon:800000 mediumaquamarine:66cdaa mediumblue:0000cd
mediumorchid:ba55d3 mediumpurple:9370db mediumseagreen:3cb371 mediumslateblue:7b68ee mediumspringgreen:00fa9a
mediumturquoise:48d1cc mediumvioletred:c71585 midnightblue:191970 mintcream:f5fffa mistyrose:ffe4e1 moccasin:ffe4b5
navajowhite:ffdead navy:000080 oldlace:fdf5e6 olive:808000 olivedrab:6b8e23 orange:ffa500 orangered:ff4500
orchid:da70d6 palegoldenrod:eee8aa palegreen:98fb98 paleturquoise:afeeee palevioletred:db7093 papayawhip:ffefd5
peachpuff:ffdab9 peru:cd853f pink:ffc0cb plum:dda0dd powderblue:b0e0e6 purple:800080 red:ff0000 rosybrown:bc8f8f
royalblue:4169e1 saddlebrown:8b4513 salmon:fa8072 sandybrown:f4a460 seagreen:2e8b57 seashell:fff5ee sienna:a0522d
silver:c0c0c0 skyblue:87ceeb slateblue:6a5acd slategray:708090 slategrey:708090 snow:fffafa springgreen:00ff7f
steelblue:4682b4 tan:d2b48c teal:008080 thistle:d8bfd8 tomato:ff6347 turquoise:40e0d0 violet:ee82ee wheat:f5deb3
white:ffffff whitesmoke:f5f5f5 yellow:ffff00 yellowgreen:9acd32""".split())


def colour(said) -> str | None:
    """`Gold` or `#FFD700` as `#ffd700`; anything else is no colour."""
    if not isinstance(said, str):
        return None
    word = said.strip().lower()
    hexa = word[1:] if re.fullmatch(r"#(?:[0-9a-f]{3}|[0-9a-f]{6})", word) else _NAMES.get(word)
    if hexa is None:
        return None
    return "#" + (hexa if len(hexa) == 6 else "".join(c * 2 for c in hexa))


def _light(c: str) -> float:
    parts = [int(c[i:i + 2], 16) / 255 for i in (1, 3, 5)]
    r, g, b = (x / 12.92 if x <= 0.03928 else ((x + 0.055) / 1.055) ** 2.4 for x in parts)
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def _apart(a: str, b: str) -> float:
    x, y = sorted((_light(a), _light(b)), reverse=True)
    return (x + 0.05) / (y + 0.05)


@lru_cache(4096)
def _pair(fill: str | None, ink: str | None) -> tuple[str | None, str | None] | None:
    """What one cell wears. On a colour, the text is always one that can be read; without one, black and white
    text is the table's own."""
    if fill == "#ffffff":
        fill = None
    if fill is None:
        return None if ink in (None, "#000000", "#ffffff") else (None, ink)
    if ink is None or _apart(fill, ink) < 3:
        ink = max("#1b2733", "#ffffff", key=lambda c: _apart(fill, c))
    return fill, ink


def pair(fill, ink) -> tuple[str | None, str | None] | None:
    return _pair(colour(fill), colour(ink))


class Paint:
    """The colours of a table: a few pairs, and which one each cell of a coloured column wears.
    `empty` is what the cells of a cross-table wear where there is no line, by column.
    `lost` names the columns whose rule could not be worked out."""

    def __init__(self, columns: dict, lost: list, empty: dict | None = None):
        self.pairs, self.cols, self.lost, known = [], {}, lost, {}
        self.empty = {at: one for at, one in (empty or {}).items() if one is not None}
        for at, cells in columns.items():
            line = []
            for one in cells:
                if one is not None and one not in known:
                    known[one] = len(self.pairs)
                    self.pairs.append(one)
                line.append(None if one is None else known[one])
            if any(n is not None for n in line):
                self.cols[at] = line

    def at(self, row: int | None, column: int) -> tuple[str | None, str | None] | None:
        if row is None:
            return self.empty.get(column)
        cells = self.cols.get(column)
        n = cells[row] if cells and row < len(cells) else None
        return None if n is None else self.pairs[n]

    def doc(self) -> dict | None:
        """As the page receives it."""
        return {"pairs": self.pairs, "cols": self.cols, "lost": self.lost,
                "empty": self.empty} if self.cols or self.empty or self.lost else None
