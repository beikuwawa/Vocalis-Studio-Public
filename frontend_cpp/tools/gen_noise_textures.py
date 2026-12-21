# Copyright (C) 2026 Diderde
# SPDX-License-Identifier: GPL-3.0-only
"""生成 QML 前端的两张静态材质贴图（固定种子，可重复产出）。

- ``noise-light.png`` / ``noise-dark.png``：64×64 平铺噪点，参数与 Widgets 侧
  ``voicepack_ui/theme.py::_noise_brush`` 对齐（同一种子 20261017、同一色调与
  alpha 上限），这样两套前端的"砂"看起来是同一材质。
- ``badge-glow.png``：64×64 阶段徽章的径向高光 + 噪点，圆外全透明，平铺不需要
  再裁圆（徽章直径 26/30，按 PreserveAspectFit 缩小使用）。

为什么是预生成而不是运行期 Canvas：QML 侧禁止 JS 函数/循环（docs/frontend_qml.md
§3），且 Canvas 的首次绘制要等一个渲染轮次，``--screenshot`` 单帧抓图会拍不到。
贴图是静态字节，Image.Tile 由场景图平铺，resize 不需要重画。

用法（改参数后重跑，产物入库）：
    .venv/Scripts/python.exe frontend_cpp/tools/gen_noise_textures.py
"""
from __future__ import annotations

import random
from pathlib import Path

from PySide6.QtGui import QColor, QImage

OUT = Path(__file__).resolve().parent.parent / "assets" / "textures"
SIZE = 64
SEED = 20261017  # 与 voicepack_ui/theme.py 的噪点种子一致
LIGHT_TONE = QColor(120, 100, 82)
DARK_TONE = QColor(196, 210, 250)


def _blank() -> QImage:
    image = QImage(SIZE, SIZE, QImage.Format.Format_ARGB32_Premultiplied)
    image.fill(0)
    return image


def noise_tile(tone: QColor, density: float, max_alpha: int) -> QImage:
    """64×64 细颗粒：density 比例的像素落点，alpha 0..max_alpha。"""
    image = _blank()
    rng = random.Random(SEED)
    for y in range(SIZE):
        for x in range(SIZE):
            if rng.random() >= density:
                continue
            value = QColor(tone)
            value.setAlpha(rng.randint(0, max_alpha))
            image.setPixelColor(x, y, value)
    return image


def badge_glow() -> QImage:
    """径向高光（白，中心偏上）+ 很淡的暖色噪点；圆外透明。"""
    image = _blank()
    rng = random.Random(SEED)
    center = SIZE / 2.0
    radius = center - 1.0
    # 噪点先铺 2×2 块：徽章实际显示 26~30px，1px 颗粒缩小后会消失
    specks: list[tuple[int, int, int]] = []
    for y in range(SIZE):
        for x in range(SIZE):
            dx, dy = x + 0.5 - center, y + 0.5 - center
            if dx * dx + dy * dy > radius * radius:
                continue
            if rng.random() < 0.06:
                specks.append((x, y, rng.randint(0, 10)))
    for y in range(SIZE):
        for x in range(SIZE):
            dx, dy = x + 0.5 - center, y + 0.5 - center
            distance = (dx * dx + dy * dy) ** 0.5
            if distance > radius:
                continue
            # 光源中心在偏上 0.42R：越靠外越淡，边缘归零（不出现硬切线）
            glow_center_y = center - radius * 0.16
            gdx, gdy = x + 0.5 - center, y + 0.5 - glow_center_y
            glow_distance = (gdx * gdx + gdy * gdy) ** 0.5
            falloff = max(0.0, 1.0 - glow_distance / (radius * 1.05))
            alpha = int(round(255 * 0.20 * falloff ** 1.6))
            if alpha <= 0:
                continue
            value = QColor(255, 255, 255, alpha)
            image.setPixelColor(x, y, value)
    for x, y, alpha in specks:
        if alpha <= 0:
            continue
        # 2×2 块叠加（半透明混合由 setPixelColor 覆盖，颗粒本身很淡）
        for dy in range(2):
            for dx in range(2):
                px, py = x + dx, y + dy
                if px >= SIZE or py >= SIZE:
                    continue
                current = image.pixelColor(px, py)
                if current.alpha() == 0:
                    continue
                blend = QColor(LIGHT_TONE)
                blend.setAlpha(min(255, current.alpha() + alpha))
                image.setPixelColor(px, py, blend)
    return image


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    targets = {
        "noise-light.png": noise_tile(LIGHT_TONE, 0.06, 7),
        "noise-dark.png": noise_tile(DARK_TONE, 0.04, 8),
        "badge-glow.png": badge_glow(),
    }
    for name, image in targets.items():
        path = OUT / name
        if not image.save(str(path)):
            raise SystemExit(f"save failed: {path}")
        print(f"{path.relative_to(OUT.parent.parent)} {image.width()}x{image.height()}"
              f" {path.stat().st_size} bytes")


if __name__ == "__main__":
    main()
