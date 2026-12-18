"""Floating selection toolbar for NovaShade alignment / distribution (Qt only)."""

from __future__ import annotations

from typing import Dict, Optional, Tuple

from .qt_compat import QtCore, QtGui, QtWidgets
from . import theme

# action -> (icon painter, tooltip)
_ACTIONS = [
    ("left", "Align Left"),
    ("hcenter", "Align Horizontal Center"),
    ("right", "Align Right"),
    ("distX", "Distribute Horizontally"),
    ("top", "Align Top"),
    ("vcenter", "Align Vertical Center"),
    ("bottom", "Align Bottom"),
    ("distY", "Distribute Vertically"),
]


def _draw_icon(p: QtGui.QPainter, action: str) -> None:
    if action == "left":
        p.drawLine(QtCore.QPointF(2.0, 1.0), QtCore.QPointF(2.0, 15.0))
        p.drawRect(QtCore.QRectF(4.0, 3.0, 9.0, 3.0))
        p.drawRect(QtCore.QRectF(4.0, 10.0, 6.0, 3.0))
    elif action == "hcenter":
        p.drawLine(QtCore.QPointF(8.0, 1.0), QtCore.QPointF(8.0, 15.0))
        p.drawRect(QtCore.QRectF(3.0, 3.0, 10.0, 3.0))
        p.drawRect(QtCore.QRectF(5.0, 10.0, 6.0, 3.0))
    elif action == "right":
        p.drawLine(QtCore.QPointF(14.0, 1.0), QtCore.QPointF(14.0, 15.0))
        p.drawRect(QtCore.QRectF(3.0, 3.0, 9.0, 3.0))
        p.drawRect(QtCore.QRectF(6.0, 10.0, 6.0, 3.0))
    elif action == "distX":
        p.drawLine(QtCore.QPointF(1.5, 1.0), QtCore.QPointF(1.5, 15.0))
        p.drawLine(QtCore.QPointF(14.5, 1.0), QtCore.QPointF(14.5, 15.0))
        p.drawRect(QtCore.QRectF(6.0, 4.0, 4.0, 8.0))
    elif action == "top":
        p.drawLine(QtCore.QPointF(1.0, 2.0), QtCore.QPointF(15.0, 2.0))
        p.drawRect(QtCore.QRectF(3.0, 4.0, 3.0, 9.0))
        p.drawRect(QtCore.QRectF(10.0, 4.0, 3.0, 6.0))
    elif action == "vcenter":
        p.drawLine(QtCore.QPointF(1.0, 8.0), QtCore.QPointF(15.0, 8.0))
        p.drawRect(QtCore.QRectF(3.0, 3.0, 3.0, 10.0))
        p.drawRect(QtCore.QRectF(10.0, 5.0, 3.0, 6.0))
    elif action == "bottom":
        p.drawLine(QtCore.QPointF(1.0, 14.0), QtCore.QPointF(15.0, 14.0))
        p.drawRect(QtCore.QRectF(3.0, 3.0, 3.0, 9.0))
        p.drawRect(QtCore.QRectF(10.0, 6.0, 3.0, 6.0))
    elif action == "distY":
        p.drawLine(QtCore.QPointF(1.0, 1.5), QtCore.QPointF(15.0, 1.5))
        p.drawLine(QtCore.QPointF(1.0, 14.5), QtCore.QPointF(15.0, 14.5))
        p.drawRect(QtCore.QRectF(4.0, 6.0, 8.0, 4.0))


def _make_icon(action: str, color: hex) -> QtGui.QIcon:
    pm = QtGui.QPixmap(32, 32)
    pm.setDevicePixelRatio(2.0)
    pm.fill(QtCore.Qt.transparent)
    p = QtGui.QPainter(pm)
    p.setRenderHint(QtGui.QPainter.Antialiasing, True)
    pen = QtGui.QPen(QtGui.QColor(color))
    pen.setWidthF(1.3)
    p.setPen(pen)
    p.setBrush(QtCore.Qt.NoBrush)
    _draw_icon(p, action)
    p.end()
    return QtGui.QIcon(pm)


class AlignmentToolbar(QtWidgets.QFrame):
    """8-button floating toolbar shown above the current node selection."""

    action_requested = QtCore.Signal(str)

    def __init__(self, parent: QtWidgets.QWidget) -> None:
        super().__init__(parent)
        self.setObjectName("nsAlignToolbar")
        self.setAttribute(QtCore.Qt.WA_TransparentForMouseEvents, False)
        self.setStyleSheet(
            "#nsAlignToolbar { background: #26282C; border: 1px solid #4A4D53; border-radius: 6px; }"
            "QToolButton { background: transparent; border: 1px solid transparent; border-radius: 4px; padding: 2px; }"
            "QToolButton:hover { background: #3A3E45; border-color: #555A62; }"
            "QToolButton:pressed { background: #30343A; }"
            "QToolButton:disabled { background: transparent; border-color: transparent; }"
        )
        lay = QtWidgets.QHBoxLayout(self)
        lay.setContentsMargins(5, 4, 5, 4)
        lay.setSpacing(1)
        self._buttons: Dict[str, QtWidgets.QToolButton] = {}
        for idx, (action, tip) in enumerate(_ACTIONS):
            if idx == 4:
                sep = QtWidgets.QFrame(self)
                sep.setFrameShape(QtWidgets.QFrame.VLine)
                sep.setFixedWidth(1)
                sep.setStyleSheet("background: #4A4D53; border: none;")
                lay.addWidget(sep)
            btn = QtWidgets.QToolButton(self)
            btn.setFixedSize(24, 24)
            btn.setIconSize(QtCore.QSize(16, 16))
            btn.setToolTip(tip)
            btn.setFocusPolicy(QtCore.Qt.NoFocus)
            btn.setAutoRaise(True)
            btn.clicked.connect(lambda checked=False, a=action: self.action_requested.emit(a))
            self._buttons[action] = btn
            lay.addWidget(btn)
        self._states: Dict[str, Tuple[str, Optional[str]]] = {}
        self.setEnabled(False)
        self.adjustSize()
        self.hide()

    def set_states(self, states: Dict[str, Tuple[str, Optional[str]]]) -> None:
        self.setEnabled(True)
        self._states = dict(states)
        for action, btn in self._buttons.items():
            st, _reason = states.get(action, ("na", None))
            if st == "ok":
                btn.setEnabled(True)
                btn.setIcon(_make_icon(action, "#D6DADF"))
            elif st == "done":
                btn.setEnabled(False)
                btn.setIcon(_make_icon(action, theme.ACCENT_BLUE))
            else:
                btn.setEnabled(False)
                btn.setIcon(_make_icon(action, "#666A70"))

    def buttons(self) -> Dict[str, QtWidgets.QToolButton]:
        return dict(self._buttons)