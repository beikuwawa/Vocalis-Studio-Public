"""Theme JSON loader for the Widgets theming engine (internal; business code must not import it).

本文件只保留主题 JSON 的读取入口：:class:`Theme` 的 ``load`` / ``names``，以及
``__init__`` 解析出的 palette/type 等属性；历史遗留的 QSS / QPalette 发射层已删除
（Widgets 的样式统一由 :mod:`voicepack_ui.theme` 的角色表生成，不再需要第二套样式源）。

    from voicepack_ui.qttheme import Theme
    Theme.load("vocalis-light")   # voicepack_ui/themes/*.json
"""

from __future__ import annotations

import json
import os
from typing import Any

THEMES_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "themes")


def _luminance(hexcolor: str) -> float:
    h = hexcolor.lstrip("#")
    if len(h) != 6:
        return 0.5
    r, g, b = (int(h[i : i + 2], 16) / 255 for i in (0, 2, 4))

    def lin(c: float) -> float:
        return c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4

    return 0.2126 * lin(r) + 0.7152 * lin(g) + 0.0722 * lin(b)


class Theme:
    def __init__(self, data: dict[str, Any]):
        self.data = data
        self.name: str = data["name"]
        self.label: str = data.get("label", data["name"])
        self.personality: str = data.get("personality", "")
        p = data["palette"]
        self.is_dark = _luminance(p["bg"]) < 0.35
        # 原始 palette 字典：theme.py 按角色表读取（p/is_dark/type 是既有消费面）。
        self.p = p
        self.radius = data["radius"]
        self.space = data["space"]
        self.type = data["type"]
        self.control = data["control"]
        self.window = data["window"]
        self.motion = data["motion"]
        # A theme is not only colour: shell / card material / option effect / page transition
        # live here, so two themes can feel like different products on the same widget tree.
        self.style: dict = data.get("style", {})
        # 保留属性：QSS/字体解析层删除后当前无消费者，语义仍随主题文件保存。
        self.resolved_family: str | None = None

    # ---------------------------------------------------------------- loading
    @staticmethod
    def load(spec: str) -> "Theme":
        """spec = builtin name, or path to a .json theme file."""
        cand = spec if spec.endswith(".json") else os.path.join(THEMES_DIR, f"{spec}.json")
        if not os.path.isfile(cand):
            alt = os.path.join(os.getcwd(), spec + ".json" if not spec.endswith(".json") else spec)
            if os.path.isfile(alt):
                cand = alt
            else:
                raise FileNotFoundError(f"theme not found: {spec} (searched {THEMES_DIR})")
        with open(cand, "r", encoding="utf-8") as fh:
            return Theme(json.load(fh))

    @staticmethod
    def names() -> list[str]:
        return sorted(os.path.splitext(f)[0] for f in os.listdir(THEMES_DIR) if f.endswith(".json"))
