# -*- coding: utf-8 -*-
"""设计 token：间距 / 圆角 / 字号 / 动效时长的唯一来源。

QSS 里用 theme_manager 注入的 `$space_*` / `$radius_*` / `$font_*` 占位符；
Python 侧直接 import 这里的常量。档位刻意保持少而稳定（4pt 栅格），
避免界面里再出现 5/7/9 这种随手值。
"""

# 间距（像素）
SPACE = {"xs": 4, "sm": 8, "md": 12, "lg": 16, "xl": 24}

# 圆角（像素）：小控件 / 控件 / 卡片 / 浮层 / 胶囊
# pill 给"期望是半圆或胶囊"的控件（主按钮、滑块手柄）：Qt 会把超过半径的圆角
# 自动钳成半圆，所以给一个大值即可，不需要按控件高度逐个算。
RADIUS = {"xs": 4, "sm": 6, "md": 10, "lg": 14, "pill": 999}

# 字号（像素）：角标 / 说明 / 正文 / 小标题 / 页面标题
FONT = {"micro": 11, "caption": 12, "body": 13, "label": 15, "title": 20}

# 动效时长（毫秒）：反馈 / 状态变化 / 强调
MOTION = {"fast": 120, "base": 200, "slow": 320}

# 缓动曲线名（与 ui.motion 中的 QEasingCurve 名称对应）
EASING = {"enter": "OutCubic", "switch": "InOutCubic", "feedback": "OutQuad"}


def qss_params() -> dict:
    """展开成 QSS 占位符参数（值为带 px 的字符串）。"""
    params = {}
    for group, table in (("space", SPACE), ("radius", RADIUS), ("font", FONT)):
        for name, value in table.items():
            params[f"{group}_{name}"] = f"{value}px"
    return params
