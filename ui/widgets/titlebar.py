# -*- coding: utf-8 -*-
"""自绘标题栏：无边框(毛玻璃)窗口的顶部栏 + 窗口控制按钮 + 拖拽/双击最大化。

- 拖拽：点中栏内空白（非按钮区）按住左键移动 → QWindow.startSystemMove()；
- 双击空白：最大化/还原切换；
- 右侧三按钮：最小化 / 最大化·还原 / 关闭（透明按钮，QSS 主题化）；
- 普通(非无边框)窗口下窗口控制按钮自动隐藏（由主窗口 setVisible 控制）。
"""
from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QWidget, QHBoxLayout, QLabel, QPushButton, QToolButton


class WindowControls(QWidget):
    """窗口控制按钮组：最小化 / 最大化·还原 / 关闭。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(2)

        self.btn_min = QToolButton()
        self.btn_min.setText("─")
        self.btn_min.setProperty("role", "winctl")
        self.btn_min.setToolTip("最小化")
        self.btn_min.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_min.clicked.connect(self._on_min)
        lay.addWidget(self.btn_min)

        self.btn_max = QToolButton()
        self.btn_max.setText("▢")
        self.btn_max.setProperty("role", "winctl")
        self.btn_max.setToolTip("最大化 / 还原")
        self.btn_max.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_max.clicked.connect(self._on_max)
        lay.addWidget(self.btn_max)

        self.btn_close = QToolButton()
        self.btn_close.setText("✕")
        self.btn_close.setProperty("role", "winctl_close")
        self.btn_close.setToolTip("关闭")
        self.btn_close.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_close.clicked.connect(self._on_close)
        lay.addWidget(self.btn_close)

    def _win(self):
        return self.window()

    def _on_min(self):
        w = self._win()
        if w is not None:
            w.showMinimized()

    def _on_max(self):
        w = self._win()
        if w is None:
            return
        if w.isMaximized():
            w.showNormal()
        else:
            w.showMaximized()

    def _on_close(self):
        w = self._win()
        if w is not None:
            w.close()

    def refresh_max_state(self):
        """最大化/还原状态变化时更新按钮符号（可选调用）。"""
        w = self._win()
        if w is None:
            return
        self.btn_max.setText("▣" if w.isMaximized() else "▢")


class TitleBar(QWidget):
    """顶部栏（毛玻璃窗口也用此栏）：标题 + 主题切换 + 窗口控制 + 拖拽/双击。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("TopBar")
        lay = QHBoxLayout(self)
        lay.setContentsMargins(12, 8, 12, 8)
        lay.setSpacing(12)

        self.title_label = QLabel("🔍 重复文件查找工具")
        self.title_label.setProperty("role", "title")
        lay.addWidget(self.title_label)

        lay.addStretch(1)

        self.theme_btn = QPushButton("🌙 深色")
        self.theme_btn.setProperty("role", "primary")
        self.theme_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        lay.addWidget(self.theme_btn)

        self.controls = WindowControls()
        lay.addWidget(self.controls)

    # ---------- 拖拽 / 双击 ----------
    def mousePressEvent(self, e):
        # 仅左键、且命中空白区（按钮子控件会自行处理事件，不冒泡到这里）
        if e.button() == Qt.MouseButton.LeftButton:
            self._press_pos = e.position().toPoint()
        else:
            self._press_pos = None
        super().mousePressEvent(e)

    def mouseMoveEvent(self, e):
        if self._press_pos is not None and e.buttons() & Qt.MouseButton.LeftButton:
            win = self.window()
            handle = win.windowHandle() if win is not None else None
            if handle is not None and hasattr(handle, "startSystemMove"):
                handle.startSystemMove()
                self._press_pos = None  # 交给系统接管，避免重复触发
                return
        super().mouseMoveEvent(e)

    def mouseDoubleClickEvent(self, e):
        if e.button() == Qt.MouseButton.LeftButton:
            win = self.window()
            if win is not None:
                if win.isMaximized():
                    win.showNormal()
                else:
                    win.showMaximized()
            return
        super().mouseDoubleClickEvent(e)
