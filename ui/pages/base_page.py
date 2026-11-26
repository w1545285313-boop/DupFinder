# -*- coding: utf-8 -*-
"""页面基类：统一标题与说明占位。"""
from PyQt6.QtWidgets import QWidget, QVBoxLayout, QLabel


class BasePage(QWidget):
    def __init__(self, title: str, desc: str = "", parent=None):
        super().__init__(parent)
        self.page_title = title
        lay = QVBoxLayout(self)
        title_label = QLabel(title)
        title_label.setProperty("role", "title")
        lay.addWidget(title_label)
        if desc:
            caption = QLabel(desc)
            caption.setProperty("role", "caption")
            caption.setWordWrap(True)
            lay.addWidget(caption)
        lay.addStretch(1)
