"""Ultra-lightweight Material Browser sidebar for NovaShade."""

from __future__ import annotations

from typing import Any

from .qt_compat import (
    NodeMmbDragSession,
    QAction,
    QtCore,
    QtGui,
    QtWidgets,
    event_pos,
)
from . import maya_bridge, theme
from .node_catalog import NodeCatalog


class _MaterialRowWidget(QtWidgets.QWidget):
    """Compact row displaying swatch color, node name, type/extra subtitle, and count badge."""

    def __init__(self, mat_info: dict[str, Any], label: str, parent=None) -> None:
        super().__init__(parent)
        self.mat_name = mat_info["name"]

        layout = QtWidgets.QHBoxLayout(self)
        layout.setContentsMargins(6, 4, 6, 4)
        layout.setSpacing(8)

        r, g, b = mat_info.get("color", (0.45, 0.48, 0.55))
        swatch = QtWidgets.QLabel()
        swatch.setFixedSize(12, 12)
        swatch.setStyleSheet(
            f"background-color: rgb({int(r*255)}, {int(g*255)}, {int(b*255)}); "
            "border: 1px solid #6E6E6E; border-radius: 6px;"
        )
        layout.addWidget(swatch)

        col = QtWidgets.QVBoxLayout()
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(0)

        name_lbl = QtWidgets.QLabel(mat_info["name"])
        name_lbl.setStyleSheet(f"color: {theme.TEXT_PRIMARY}; font-size: 13px; font-weight: 600; background: transparent;")
        col.addWidget(name_lbl)

        sub = f"{label}"
        if mat_info.get("is_default"):
            sub += " • Default"
        extra = mat_info.get("subtitle_extra")
        if extra:
            sub += f" • {extra}"
        sub_lbl = QtWidgets.QLabel(sub)
        sub_lbl.setStyleSheet(f"color: {theme.TEXT_MUTED}; font-size: 11px; background: transparent;")
        col.addWidget(sub_lbl)
        layout.addLayout(col, 1)

        count = int(mat_info.get("assigned_count", 0))
        if count > 0:
            cnt_lbl = QtWidgets.QLabel(str(count))
            cnt_lbl.setToolTip(mat_info.get("badge_tooltip") or f"Assigned to {count} object/face set(s)")
            cnt_lbl.setStyleSheet(
                "color: #F7F7F7; background-color: #5E5E5E; border-radius: 8px; "
                "padding: 1px 6px; font-size: 11px; font-weight: 600;"
            )
            layout.addWidget(cnt_lbl)


class _DraggableMaterialList(QtWidgets.QListWidget):
    """QListWidget supporting LMB & MMB drag-and-drop onto Graph Canvas and Inspector slots."""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._drag_item: QtWidgets.QListWidgetItem | None = None
        self._drag_pos = QtCore.QPoint()
        self._drag_button: Any = None
        self._suppress_next_click: bool = False
        self._drag_badge_label = "Material"
        self._drag_badge_color = "#E05A66"

    def set_drag_badge(self, label: str, color: str) -> None:
        self._drag_badge_label = label
        self._drag_badge_color = color

    def consume_suppress_click(self) -> bool:
        if self._suppress_next_click:
            self._suppress_next_click = False
            return True
        return False

    def mousePressEvent(self, event: QtGui.QMouseEvent) -> None:
        self._suppress_next_click = False
        btn = event.button()
        if btn in (QtCore.Qt.MiddleButton, QtCore.Qt.LeftButton):
            pos = event_pos(event)
            item = self.itemAt(pos)
            if item is not None and item.data(QtCore.Qt.UserRole):
                self._drag_item = item
                self._drag_pos = pos
                self._drag_button = btn
                if btn == QtCore.Qt.MiddleButton:
                    event.accept()
                    return
            else:
                self._drag_item = None
                self._drag_button = None
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QtGui.QMouseEvent) -> None:
        if NodeMmbDragSession.is_active():
            trig = self._drag_button or QtCore.Qt.MiddleButton
            if not (event.buttons() & trig):
                NodeMmbDragSession.finish(QtGui.QCursor.pos())
                self._drag_item = None
                self._drag_button = None
            else:
                NodeMmbDragSession.update(QtGui.QCursor.pos())
            event.accept()
            return

        if self._drag_item is not None and self._drag_button is not None:
            trig = self._drag_button
            if not (event.buttons() & trig):
                self._drag_item = None
                self._drag_button = None
                event.accept()
                return
            pos = event_pos(event)
            if (pos - self._drag_pos).manhattanLength() >= QtWidgets.QApplication.startDragDistance():
                mat_name = str(self._drag_item.data(QtCore.Qt.UserRole) or "")
                self._drag_item = None
                self._drag_button = None
                if trig == QtCore.Qt.LeftButton:
                    self._suppress_next_click = True
                if mat_name:
                    NodeMmbDragSession.begin(
                        mat_name,
                        self._drag_badge_label,
                        self._drag_badge_color,
                        QtGui.QCursor.pos(),
                        host_widget=self,
                        trigger_button=trig,
                        allow_canvas_drop=True,
                    )
            event.accept()
            return
        super().mouseMoveEvent(event)

    def focusOutEvent(self, event: QtGui.QFocusEvent) -> None:
        if NodeMmbDragSession.is_active():
            NodeMmbDragSession.cancel()
        self._drag_item = None
        self._drag_button = None
        super().focusOutEvent(event)

    def mouseReleaseEvent(self, event: QtGui.QMouseEvent) -> None:
        if NodeMmbDragSession.is_active():
            NodeMmbDragSession.finish(QtGui.QCursor.pos())
            self._drag_item = None
            self._drag_button = None
            event.accept()
            return

        was_mmb = self._drag_button == QtCore.Qt.MiddleButton
        self._drag_item = None
        self._drag_button = None
        if was_mmb:
            event.accept()
            return
        if self._suppress_next_click:
            event.accept()
            return
        super().mouseReleaseEvent(event)


_BROWSER_TABS = (
    ("materials", "Mat", "Materials", "SCENE MATERIALS", "Filter materials...", "Material", "#E05A66"),
    ("textures", "Tex", "Textures", "SCENE TEXTURES", "Filter textures...", "Texture", "#32B892"),
    ("utilities", "Util", "Utilities", "SCENE UTILITIES", "Filter utilities...", "Utility", "#E8A63C"),
    ("shading_groups", "SG", "Shading Groups", "SHADING GROUPS", "Filter shading groups...", "Shading Group", "#A57EF5"),
    ("lights", "Light", "Lights", "SCENE LIGHTS", "Filter lights...", "Light", "#F2C94C"),
)

_TAB_BTN_QSS = (
    "QToolButton { background-color: #424242; color: #CCCCCC; border: 1px solid #595959; "
    "border-radius: 3px; padding: 2px 1px; font-size: 10.5px; font-weight: 600; }"
    "QToolButton:hover { background-color: #555555; color: #FFFFFF; }"
    "QToolButton:checked { background-color: #4B89B8; border-color: #66A8DC; color: #FFFFFF; }"
)


class MaterialPanel(QtWidgets.QWidget):
    """Left sidebar browsing scene Materials, Textures, Utilities, Shading Groups, and Lights."""

    material_graph_requested = QtCore.Signal(str)
    material_graph_new_tab_requested = QtCore.Signal(str)
    material_append_node_requested = QtCore.Signal(str)
    material_append_network_requested = QtCore.Signal(str)
    create_material_requested = QtCore.Signal(object)
    graph_selection_requested = QtCore.Signal()
    status_message = QtCore.Signal(str)

    def __init__(self, catalog: NodeCatalog, parent=None) -> None:
        super().__init__(parent)
        self._catalog = catalog
        self._materials: list[dict[str, Any]] = []
        self._active_category: str = "materials"
        self._tab_buttons: dict[str, QtWidgets.QToolButton] = {}

        layout = QtWidgets.QVBoxLayout(self)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.setSpacing(6)

        self._header_lbl = QtWidgets.QLabel("SCENE MATERIALS")
        self._header_lbl.setObjectName("SectionHeader")
        layout.addWidget(self._header_lbl)

        # Compact 5-tab browser bar
        tab_row = QtWidgets.QHBoxLayout()
        tab_row.setContentsMargins(0, 0, 0, 0)
        tab_row.setSpacing(2)
        self._tab_group = QtWidgets.QButtonGroup(self)
        self._tab_group.setExclusive(True)
        for cat_key, short_lbl, tip_lbl, _hdr, _ph, _b_lbl, _b_col in _BROWSER_TABS:
            btn = QtWidgets.QToolButton()
            btn.setText(short_lbl)
            btn.setToolTip(f"Browse Scene {tip_lbl}")
            btn.setCheckable(True)
            btn.setMinimumWidth(0)
            btn.setFixedHeight(24)
            btn.setSizePolicy(QtWidgets.QSizePolicy.Expanding, QtWidgets.QSizePolicy.Fixed)
            btn.setStyleSheet(_TAB_BTN_QSS)
            btn.clicked.connect(lambda _=False, k=cat_key: self.set_category(k))
            self._tab_group.addButton(btn)
            self._tab_buttons[cat_key] = btn
            tab_row.addWidget(btn)
        self._tab_buttons["materials"].setChecked(True)
        layout.addLayout(tab_row)

        # Action row
        btn_row = QtWidgets.QHBoxLayout()
        btn_row.setSpacing(5)

        self._new_mat_btn = QtWidgets.QToolButton()
        self._new_mat_btn.setObjectName("PrimaryBtn")
        self._new_mat_btn.setText("+ Mat")
        self._new_mat_btn.setPopupMode(QtWidgets.QToolButton.MenuButtonPopup)
        self._new_mat_btn.setToolTip("Create shader for active renderer (dropdown for Redshift / Arnold / V-Ray / Maya)")
        self._new_mat_btn.clicked.connect(lambda: self.create_material_requested.emit(None))
        mat_menu = QtWidgets.QMenu(self._new_mat_btn)
        for node_type, label in maya_bridge.get_available_material_presets():
            act = QAction(label, mat_menu)
            act.triggered.connect(lambda _=False, nt=node_type: self.create_material_requested.emit(nt))
            mat_menu.addAction(act)
        self._new_mat_btn.setMenu(mat_menu)
        btn_row.addWidget(self._new_mat_btn, 1)

        self._from_sel_btn = QtWidgets.QPushButton("From Sel")
        self._from_sel_btn.setToolTip("Graph materials/nodes on selected Maya objects")
        self._from_sel_btn.clicked.connect(self.graph_selection_requested.emit)
        btn_row.addWidget(self._from_sel_btn)

        self._refresh_btn = QtWidgets.QPushButton("↻")
        self._refresh_btn.setFixedWidth(28)
        self._refresh_btn.setToolTip("Refresh List")
        self._refresh_btn.clicked.connect(self.refresh)
        btn_row.addWidget(self._refresh_btn)

        layout.addLayout(btn_row)

        self._filter_edit = QtWidgets.QLineEdit()
        self._filter_edit.setPlaceholderText("Filter materials...")
        self._filter_edit.textChanged.connect(self._render_list)
        layout.addWidget(self._filter_edit)

        self._list = _DraggableMaterialList()
        self._list.setContextMenuPolicy(QtCore.Qt.CustomContextMenu)
        self._list.customContextMenuRequested.connect(self._open_context_menu)
        self._list.itemClicked.connect(self._on_item_clicked)
        layout.addWidget(self._list, 1)

        self.refresh()

    def active_category(self) -> str:
        return self._active_category

    def set_category(self, category: str) -> None:
        cat = (category or "materials").strip().lower()
        meta = next((t for t in _BROWSER_TABS if t[0] == cat), None)
        if meta is None:
            return
        self._active_category = cat
        btn = self._tab_buttons.get(cat)
        if btn is not None and not btn.isChecked():
            btn.setChecked(True)
        _, _, _, hdr_txt, ph_txt, badge_lbl, badge_col = meta
        self._header_lbl.setText(hdr_txt)
        self._filter_edit.setPlaceholderText(ph_txt)
        self._list.set_drag_badge(badge_lbl, badge_col)
        self.refresh()

    def selected_material(self) -> str | None:
        item = self._list.currentItem()
        if item is None:
            return None
        val = item.data(QtCore.Qt.UserRole)
        return str(val) if val else None

    def refresh(self) -> None:
        self._materials = maya_bridge.list_scene_nodes_by_category(
            self._active_category, include_defaults=True
        )
        self._render_list()

    def _render_list(self) -> None:
        q = self._filter_edit.text().strip().lower()
        self._list.clear()
        for mat in self._materials:
            extra = str(mat.get("subtitle_extra") or "").lower()
            if q and q not in mat["name"].lower() and q not in mat["node_type"].lower() and q not in extra:
                continue
            entry = self._catalog.get_entry(mat["node_type"])
            label = entry.label if entry else mat["node_type"]
            item = QtWidgets.QListWidgetItem()
            item.setData(QtCore.Qt.UserRole, mat["name"])
            item.setSizeHint(QtCore.QSize(0, 44))
            self._list.addItem(item)
            self._list.setItemWidget(item, _MaterialRowWidget(mat, label))

    def _on_item_clicked(self, item: QtWidgets.QListWidgetItem) -> None:
        if self._list.consume_suppress_click():
            return
        mat_name = item.data(QtCore.Qt.UserRole)
        if mat_name:
            if QtWidgets.QApplication.keyboardModifiers() & QtCore.Qt.ControlModifier:
                self.material_graph_new_tab_requested.emit(str(mat_name))
            else:
                self.material_graph_requested.emit(str(mat_name))

    def _open_context_menu(self, pos: QtCore.QPoint) -> None:
        item = self._list.itemAt(pos)
        node_name = item.data(QtCore.Qt.UserRole) if item else None
        cat = self._active_category

        menu = QtWidgets.QMenu(self)
        if node_name:
            act_graph = QAction(f"Graph '{node_name}'", menu)
            act_graph.triggered.connect(lambda: self.material_graph_requested.emit(node_name))
            menu.addAction(act_graph)

            act_graph_tab = QAction(f"Graph '{node_name}' in New Tab", menu)
            act_graph_tab.triggered.connect(lambda: self.material_graph_new_tab_requested.emit(node_name))
            menu.addAction(act_graph_tab)

            act_add_node = QAction(f"Add '{node_name}' to Current Graph", menu)
            act_add_node.triggered.connect(lambda: self.material_append_node_requested.emit(node_name))
            menu.addAction(act_add_node)

            act_add_net = QAction("Add Network to Current Graph", menu)
            act_add_net.triggered.connect(lambda: self.material_append_network_requested.emit(node_name))
            menu.addAction(act_add_net)

            if cat == "materials":
                act_assign = QAction("Assign to Selection", menu)
                act_assign.triggered.connect(lambda: self._assign(node_name))
                menu.addAction(act_assign)

                act_sel = QAction("Select Assigned Objects", menu)
                act_sel.triggered.connect(lambda: self._select_assigned(node_name))
                menu.addAction(act_sel)

                menu.addSeparator()
                act_dup = QAction("Duplicate Network", menu)
                act_dup.triggered.connect(lambda: self._duplicate(node_name))
                menu.addAction(act_dup)

                act_ren = QAction("Rename...", menu)
                act_ren.triggered.connect(lambda: self._rename(node_name))
                menu.addAction(act_ren)

                if node_name not in maya_bridge.DEFAULT_BUILT_IN_MATERIALS:
                    act_del = QAction("Delete Material", menu)
                    act_del.triggered.connect(lambda: self._delete(node_name))
                    menu.addAction(act_del)

            elif cat == "shading_groups":
                act_assign = QAction("Assign to Selection", menu)
                act_assign.triggered.connect(lambda: self._assign_sg(node_name))
                menu.addAction(act_assign)

                act_sel = QAction("Select Assigned Objects", menu)
                act_sel.triggered.connect(lambda: self._select_sg_members(node_name))
                menu.addAction(act_sel)

                menu.addSeparator()
                act_ren = QAction("Rename...", menu)
                act_ren.triggered.connect(lambda: self._rename(node_name))
                menu.addAction(act_ren)

                if node_name not in maya_bridge.DEFAULT_BUILT_IN_SHADING_GROUPS:
                    act_del = QAction("Delete Shading Group", menu)
                    act_del.triggered.connect(lambda: self._delete(node_name))
                    menu.addAction(act_del)

            elif cat in ("textures", "utilities"):
                act_sel = QAction("Select in Maya", menu)
                act_sel.triggered.connect(lambda: self._select_in_maya(node_name))
                menu.addAction(act_sel)

                menu.addSeparator()
                act_ren = QAction("Rename...", menu)
                act_ren.triggered.connect(lambda: self._rename(node_name))
                menu.addAction(act_ren)

                act_del = QAction("Delete Node", menu)
                act_del.triggered.connect(lambda: self._delete(node_name))
                menu.addAction(act_del)

            elif cat == "lights":
                act_sel = QAction("Select in Maya Viewport", menu)
                act_sel.triggered.connect(lambda: self._select_in_maya(node_name))
                menu.addAction(act_sel)

                menu.addSeparator()
                act_ren = QAction("Rename...", menu)
                act_ren.triggered.connect(lambda: self._rename(node_name))
                menu.addAction(act_ren)

                act_del = QAction("Delete Light", menu)
                act_del.triggered.connect(lambda: self._delete_light(node_name))
                menu.addAction(act_del)

            menu.addSeparator()

        if cat != "lights":
            act_clean = QAction("Delete Unused Materials", menu)
            act_clean.triggered.connect(self._delete_unused)
            menu.addAction(act_clean)

        if menu.actions():
            gpos = self._list.mapToGlobal(pos)
            if hasattr(menu, "exec"):
                menu.exec(gpos)
            else:
                menu.exec_(gpos)

    def _assign(self, mat_name: str) -> None:
        if maya_bridge.assign_material_to_selection(mat_name):
            self.refresh()
            self.status_message.emit(f"Assigned {mat_name} to selection")
        else:
            self.status_message.emit("Select geometry in Maya viewport first")

    def _assign_sg(self, sg_name: str) -> None:
        if maya_bridge.assign_shading_group_to_selection(sg_name):
            self.refresh()
            self.status_message.emit(f"Assigned {sg_name} to selection")
        else:
            self.status_message.emit("Select geometry in Maya viewport first")

    def _select_assigned(self, mat_name: str) -> None:
        count = maya_bridge.select_objects_with_material(mat_name)
        self.status_message.emit(f"Selected {count} object(s) using {mat_name}")

    def _select_sg_members(self, sg_name: str) -> None:
        count = maya_bridge.select_objects_in_shading_group(sg_name)
        self.status_message.emit(f"Selected {count} object(s) in {sg_name}")

    def _select_in_maya(self, node_name: str) -> None:
        if maya_bridge.select_node_in_maya(node_name):
            self.status_message.emit(f"Selected {node_name} in Maya")
        else:
            self.status_message.emit(f"Could not select {node_name}")

    def _duplicate(self, mat_name: str) -> None:
        new_mat = maya_bridge.duplicate_material(mat_name)
        if new_mat:
            self.refresh()
            self.material_append_network_requested.emit(new_mat)
            self.status_message.emit(f"Duplicated {mat_name} -> {new_mat} (added to graph)")

    def _rename(self, node_name: str) -> None:
        new_name, ok = QtWidgets.QInputDialog.getText(
            self, "Rename Node", "New name:", QtWidgets.QLineEdit.Normal, node_name
        )
        if ok and new_name.strip() and new_name.strip() != node_name:
            actual = maya_bridge.rename_node(node_name, new_name.strip())
            self.refresh()
            self.material_graph_requested.emit(actual)

    def _delete(self, node_name: str) -> None:
        maya_bridge.delete_nodes([node_name])
        self.refresh()
        self.status_message.emit(f"Deleted {node_name}")

    def _delete_light(self, light_shape: str) -> None:
        if maya_bridge.delete_light_node(light_shape):
            self.refresh()
            self.status_message.emit(f"Deleted light {light_shape}")

    def _delete_unused(self) -> None:
        removed = maya_bridge.delete_unused_materials()
        self.refresh()
        self.status_message.emit(f"Cleaned {removed} unused material(s)")
