"""Interactive QGraphicsScene & QGraphicsView shader graph canvas for NovaShade."""

from __future__ import annotations

import math
import os
from collections import defaultdict, deque
from typing import Any

from .qt_compat import (
    NodeMmbDragSession,
    QAction,
    QtCore,
    QtGui,
    QtWidgets,
    event_pos,
    exec_dialog,
    shiboken,
)
from . import layout_tools, maya_bridge, theme
from .layout_ui import AlignmentToolbar
from .graph_items import (
    DISPLAY_COMPACT,
    DISPLAY_CONNECTED,
    DISPLAY_FULL,
    NODE_WIDTH,
    BackdropItem,
    CutLineItem,
    NodeItem,
    PortItem,
    TempWireItem,
    WireItem,
)
from .history import NodeHistoryManager
from .node_catalog import NodeCatalog, port_compatibility_tier
from .port_picker import OtherAttrPickerPopup, PortPickerPopup
from .tab_search import TabSearchPopup


class GraphScene(QtWidgets.QGraphicsScene):
    """Manages shader nodes, wires, backdrops, Maya sync, and auto-layout."""

    status_message = QtCore.Signal(str)
    node_selected = QtCore.Signal(str)
    plug_edited = QtCore.Signal(str)
    graph_mutated = QtCore.Signal()
    solo_requested = QtCore.Signal(str)
    undo_requested = QtCore.Signal()
    redo_requested = QtCore.Signal()
    display_mode_changed = QtCore.Signal(int)

    def __init__(self, catalog: NodeCatalog, history: NodeHistoryManager, parent=None) -> None:
        super().__init__(parent)
        self.catalog = catalog
        self.history = history
        self.nodes: dict[str, NodeItem] = {}
        self.wires: list[WireItem] = []
        self.backdrops: list[BackdropItem] = []
        self._extra_ports: dict[str, tuple[set[str], set[str]]] = {}
        self._saved_positions: dict[str, tuple[float, float]] = {}
        self._saved_backdrops: dict[str, dict[str, Any]] = {}
        self._deleted_backdrop_uids: set[str] = set()
        self._current_seeds: list[str] = []
        self._undo_restore_candidates: list[str] = []
        self._clipboard_nodes: list[tuple[str, float, float]] = []
        self.hide_place2d: bool = False
        self.wire_routing_mode: str = "lanes"
        self.default_display_mode: int = DISPLAY_CONNECTED
        self._selected_node_set: set[NodeItem] = set()
        self._selection_deferred: bool = False
        self._inspector_deferred: bool = False
        self._inspector_emit_pending: bool = False
        self._pending_selected_node: str = ""
        self._sel_emit_timer = QtCore.QTimer(self)
        self._sel_emit_timer.setSingleShot(True)
        self._sel_emit_timer.setInterval(45)
        self._sel_emit_timer.timeout.connect(self._emit_deferred_selection)

        # Interactive wire connect state (sticky click-to-connect + magnetic snap)
        self._drag_port: PortItem | None = None
        self._temp_wire: TempWireItem | None = None
        self._snap_port: PortItem | None = None
        self._wire_sticky: bool = False
        self._wire_start_scene_pos: QtCore.QPointF = QtCore.QPointF()

        self.setSceneRect(-8000, -8000, 16000, 16000)
        self.selectionChanged.connect(self._on_selection_changed)
        self._layout_undo_stack: list[dict[str, tuple[float, float]]] = []
        self._drag_snap_items: set[str] | None = None
        self._drag_snap_offset: tuple[float, float] | None = None

    def _emit_deferred_selection(self) -> None:
        if self._inspector_deferred:
            self._inspector_emit_pending = True
            return
        self._inspector_emit_pending = False
        self.node_selected.emit(self._pending_selected_node)

    def set_selection_deferred(self, deferred: bool) -> None:
        if self._selection_deferred == deferred:
            return
        self._selection_deferred = deferred
        if not deferred:
            self._sync_selection_state(emit_now=True)

    def set_inspector_deferred(self, deferred: bool) -> None:
        if self._inspector_deferred == deferred:
            return
        self._inspector_deferred = deferred
        if deferred:
            self._sel_emit_timer.stop()
        elif not self._selection_deferred and self._inspector_emit_pending:
            self._emit_deferred_selection()

    def _sync_selection_state(self, emit_now: bool = False) -> None:
        sel_nodes = [it for it in self.selectedItems() if isinstance(it, NodeItem)]
        new_set = set(sel_nodes)
        old_set = self._selected_node_set
        if new_set != old_set:
            had_any = bool(old_set)
            has_any = bool(new_set)
            changed = new_set ^ old_set
            self._selected_node_set = new_set
            if had_any != has_any:
                for w in self.wires:
                    w.update()
            else:
                for w in self.wires:
                    if w.src_port.node_item in changed or w.dst_port.node_item in changed:
                        w.update()
        self._pending_selected_node = sel_nodes[-1].node_name if sel_nodes else ""
        if self._inspector_deferred:
            self._inspector_emit_pending = True
            self._sel_emit_timer.stop()
            return
        if emit_now:
            self._sel_emit_timer.stop()
            self._emit_deferred_selection()
        else:
            self._sel_emit_timer.start()

    def _on_selection_changed(self) -> None:
        if self._selection_deferred:
            return
        self._sync_selection_state(emit_now=False)

    def select_connected_nodes(self, upstream: bool = False, downstream: bool = False) -> tuple[int, bool]:
        """Extend the current selection with nodes connected upstream/downstream of it.

        Mirrors Maya Node Editor behaviour: the seed selection is kept and every
        reachable node along the chosen direction(s) is added. Returns
        (newly_selected_count, had_selection).
        """
        seeds = [it for it in self.selectedItems() if isinstance(it, NodeItem)]
        if not seeds:
            return 0, False
        if not (upstream or downstream):
            return 0, True

        up_adj: dict[NodeItem, set[NodeItem]] = defaultdict(set)
        down_adj: dict[NodeItem, set[NodeItem]] = defaultdict(set)
        for w in self.wires:
            s_item = w.src_port.node_item if w.src_port is not None else None
            d_item = w.dst_port.node_item if w.dst_port is not None else None
            if s_item is None or d_item is None or s_item is d_item:
                continue
            if s_item.node_name not in self.nodes or d_item.node_name not in self.nodes:
                continue
            down_adj[s_item].add(d_item)
            up_adj[d_item].add(s_item)

        found: set[NodeItem] = set()
        visited: set[NodeItem] = set(seeds)
        queue: deque[NodeItem] = deque(seeds)
        while queue:
            cur = queue.popleft()
            nxt: set[NodeItem] = set()
            if upstream:
                nxt |= up_adj.get(cur, set())
            if downstream:
                nxt |= down_adj.get(cur, set())
            for item in nxt:
                if item not in visited:
                    visited.add(item)
                    found.add(item)
                    queue.append(item)

        new_items = [it for it in found if not it.isSelected()]
        if new_items:
            self.set_selection_deferred(True)
            try:
                for it in new_items:
                    it.setSelected(True)
            finally:
                self.set_selection_deferred(False)
        return len(new_items), True

    def _selected_node_items(self) -> list[NodeItem]:
        return [it for it in self.selectedItems() if isinstance(it, NodeItem)]

    @staticmethod
    def _node_box(item: NodeItem) -> layout_tools.Box:
        p = item.pos()
        return layout_tools.Box(item.node_name, p.x(), p.y(), float(NODE_WIDTH), float(item.total_height()))

    def _push_layout_undo(self) -> None:
        snap = {name: (it.pos().x(), it.pos().y()) for name, it in self.nodes.items()}
        if not snap:
            return
        self._layout_undo_stack.append(snap)
        if len(self._layout_undo_stack) > 30:
            self._layout_undo_stack.pop(0)

    def undo_last_layout(self) -> bool:
        if not self._layout_undo_stack:
            self.status_message.emit("Nothing to undo in layout")
            return False
        snap = self._layout_undo_stack.pop()
        changed = False
        for name, (x, y) in snap.items():
            item = self.nodes.get(name)
            if item is None:
                continue
            if abs(item.pos().x() - x) > 0.01 or abs(item.pos().y() - y) > 0.01:
                item.setPos(x, y)
                changed = True
        self._assign_wire_lanes()
        self.persist_layout_to_maya()
        self.status_message.emit("Undid last layout change" if changed else "Layout already matches the last snapshot")
        return True

    def layout_action_states(self) -> dict[str, tuple[str, str | None]]:
        boxes = [self._node_box(it) for it in self._selected_node_items()]
        return {act: layout_tools.action_state(boxes, act) for act in layout_tools.ALL_ACTIONS}

    def run_layout_action(self, action: str) -> bool:
        items = self._selected_node_items()
        boxes = [self._node_box(it) for it in items]
        state, reason = layout_tools.action_state(boxes, action)
        if state == "na":
            if reason == "needTwo":
                self.status_message.emit("Select at least 2 nodes for alignment")
            elif reason == "needColumns":
                self.status_message.emit("Need at least 3 columns (lanes) to distribute horizontally")
            else:
                self.status_message.emit("Need at least 3 rows (lanes) to distribute vertically")
            return False
        if state == "done":
            self.status_message.emit("Selected nodes are already %s" % (
                "aligned" if action in layout_tools.ALIGN_ACTIONS else "evenly distributed"
            ))
            return False
        changes = layout_tools.run_action(boxes, action)
        if not changes:
            return False
        self._push_layout_undo()
        for item in items:
            if item.node_name in changes:
                nx, ny = changes[item.node_name]
                item.setPos(nx, ny)
        self._assign_wire_lanes()
        self.persist_layout_to_maya()
        label = {
            "left": "Left Align", "hcenter": "Align Horizontal Center", "right": "Right Align",
            "top": "Top Align", "vcenter": "Align Vertical Center", "bottom": "Bottom Align",
            "distX": "Distribute Horizontally", "distY": "Distribute Vertically",
        }.get(action, action)
        self.status_message.emit("%s (%d nodes)" % (label, len(items)))
        return True

    def set_hide_place2d(self, hide: bool) -> None:
        if self.hide_place2d != hide:
            self.hide_place2d = hide
            self.refresh_from_scene()

    def set_wire_routing_mode(self, mode: str) -> None:
        if mode not in ("lanes", "curved") or self.wire_routing_mode == mode:
            return
        self.wire_routing_mode = mode
        for w in self.wires:
            w.routing_mode = mode
        self._assign_wire_lanes()

    def _assign_wire_lanes(self) -> None:
        """Assign parallel gutter offsets so wires run cleanly centered in vertical lanes between columns."""
        groups: dict[int, list[tuple[WireItem, float]]] = defaultdict(list)
        skip_threshold = float(NODE_WIDTH) + 260.0
        for w in self.wires:
            p1 = w.src_port.socket_scene_pos()
            p2 = w.dst_port.socket_scene_pos()
            dx = p2.x() - p1.x()
            # Multi-column skip wires drop down cleanly in the gutter right before dst
            if dx > skip_threshold:
                base_mid = p2.x() - 56.0
            else:
                base_mid = (p1.x() + p2.x()) * 0.5
            bucket = int(round(base_mid / 80.0))
            groups[bucket].append((w, base_mid))

        spacing = 8.0
        for bucket_items in groups.values():
            bucket_items.sort(
                key=lambda pair: (
                    pair[0].dst_port.socket_scene_pos().y(),
                    pair[0].src_port.socket_scene_pos().y(),
                )
            )
            n = len(bucket_items)
            for idx, (w, base_mid) in enumerate(bucket_items):
                p1 = w.src_port.socket_scene_pos()
                p2 = w.dst_port.socket_scene_pos()
                dx = p2.x() - p1.x()
                raw_mid = (p1.x() + p2.x()) * 0.5
                lane_shift = (idx - (n - 1) * 0.5) * spacing
                if dx > 0.0:
                    max_half = max(14.0, (dx - 44.0) * 0.42)
                    lane_shift = max(-max_half, min(max_half, lane_shift))
                w.lane_offset = (base_mid - raw_mid) + lane_shift
                w.update_path()

    def rebind_wires_for_node(self, node_item: NodeItem) -> None:
        """Re-attach wires after a node rebuilds its PortItems (e.g. on collapse/expand)."""
        for w in self.wires:
            if w.src_port.node_item is node_item:
                new_src = node_item.get_port(w.src_raw_attr, "out")
                if new_src is None:
                    src_top = maya_bridge._top_attr_name(node_item.node_name, w.src_raw_attr)
                    new_src = node_item.get_port(src_top, "out")
                if new_src is not None:
                    w.src_port = new_src
                    if w not in new_src.wires:
                        new_src.wires.append(w)
                    new_src._is_connected = True
                    new_src._rebuild_paint_cache()
            if w.dst_port.node_item is node_item:
                new_dst = node_item.get_port(w.dst_raw_attr, "in")
                if new_dst is None:
                    dst_top = maya_bridge._top_attr_name(node_item.node_name, w.dst_raw_attr)
                    new_dst = node_item.get_port(dst_top, "in")
                if new_dst is not None:
                    w.dst_port = new_dst
                    if w not in new_dst.wires:
                        new_dst.wires.append(w)
                    new_dst._is_connected = True
                    new_dst._rebuild_paint_cache()
        node_item._invalidate_bake()
        self._assign_wire_lanes()

    def set_nodes_display_mode(
        self,
        mode: int,
        target_nodes: list[NodeItem] | None = None,
    ) -> None:
        """Switch display mode (1=Compact, 2=Connected Only, 3=Full) on selected nodes or all nodes."""
        if mode not in (DISPLAY_COMPACT, DISPLAY_CONNECTED, DISPLAY_FULL):
            return
        if target_nodes is None:
            sel = [it for it in self.selectedItems() if isinstance(it, NodeItem)]
            targets = sel if sel else list(self.nodes.values())
            apply_global = not sel
        else:
            targets = list(target_nodes)
            apply_global = len(targets) == len(self.nodes)

        if apply_global:
            self.default_display_mode = mode
            self.display_mode_changed.emit(mode)

        for item in targets:
            item.set_display_mode(mode, rebuild=True)

        label = {
            DISPLAY_COMPACT: "1 - Compact",
            DISPLAY_CONNECTED: "2 - Connected Only",
            DISPLAY_FULL: "3 - Full Ports",
        }[mode]
        scope = "all nodes" if apply_global else f"{len(targets)} selected node(s)"
        self.status_message.emit(f"Display mode: {label} ({scope})")

    def _sync_connected_attrs_from_edges(
        self,
        edges: list[tuple[str, str, str, str]],
        target_items: list[NodeItem] | None = None,
    ) -> None:
        conn_in: dict[str, set[str]] = defaultdict(set)
        conn_out: dict[str, set[str]] = defaultdict(set)
        for src_node, src_attr, dst_node, dst_attr in edges:
            src_clean = src_attr.split("[", 1)[0]
            dst_clean = dst_attr.split("[", 1)[0]
            conn_out[src_node].add(src_clean)
            conn_out[src_node].add(maya_bridge._top_attr_name(src_node, src_attr))
            conn_in[dst_node].add(dst_clean)
            conn_in[dst_node].add(maya_bridge._top_attr_name(dst_node, dst_attr))

        items = list(target_items) if target_items is not None else list(self.nodes.values())
        for item in items:
            item.sync_connected_attrs(
                conn_in.get(item.node_name, set()),
                conn_out.get(item.node_name, set()),
            )

    def _sync_node_connected_ports(self, target_items: list[NodeItem] | None = None) -> None:
        edges = [
            (
                w.src_port.node_item.node_name,
                w.src_raw_attr,
                w.dst_port.node_item.node_name,
                w.dst_raw_attr,
            )
            for w in self.wires
        ]
        self._sync_connected_attrs_from_edges(edges, target_items=target_items)

    def notify_plug_edited(self, node_name: str) -> None:
        self.plug_edited.emit(node_name)

    def snapshot_positions(self) -> dict[str, list[float]]:
        for name, item in self.nodes.items():
            p = item.pos()
            self._saved_positions[name] = (p.x(), p.y())
        return {k: [round(v[0], 1), round(v[1], 1)] for k, v in self._saved_positions.items()}

    def snapshot_backdrops(self) -> None:
        for bd in self.backdrops:
            if not bd.owner_seed and self._current_seeds:
                bd.owner_seed = self._current_seeds[0]
            self._saved_backdrops[bd.uid] = bd.to_dict()
            self._deleted_backdrop_uids.discard(bd.uid)

    def sync_backdrop_state(self, bd: BackdropItem | None = None) -> None:
        if bd is not None:
            if not bd.owner_seed and self._current_seeds:
                bd.owner_seed = self._current_seeds[0]
            self._saved_backdrops[bd.uid] = bd.to_dict()
            self._deleted_backdrop_uids.discard(bd.uid)
        else:
            self.snapshot_backdrops()
        self.persist_layout_to_maya()

    def persist_layout_to_maya(self) -> None:
        cur_pos = self.snapshot_positions()
        self.snapshot_backdrops()

        existing_pos, existing_bds = maya_bridge.load_layout()
        merged_pos: dict[str, list[float]] = {
            k: [round(v[0], 1), round(v[1], 1)] for k, v in existing_pos.items()
        }
        merged_pos.update(cur_pos)

        merged_bds: dict[str, dict[str, Any]] = {}
        for idx, bd_data in enumerate(existing_bds):
            if not isinstance(bd_data, dict):
                continue
            uid = str(bd_data.get("uid") or f"legacy_{idx}")
            if uid in self._deleted_backdrop_uids:
                continue
            entry = dict(bd_data)
            entry["uid"] = uid
            merged_bds[uid] = entry

        for uid, bd_data in self._saved_backdrops.items():
            if uid not in self._deleted_backdrop_uids:
                merged_bds[uid] = dict(bd_data)

        maya_bridge.save_layout(merged_pos, list(merged_bds.values()))

    def restore_layout_from_maya(self) -> None:
        positions, backdrops = maya_bridge.load_layout()
        for k, v in positions.items():
            self._saved_positions.setdefault(k, v)
        for idx, bd_data in enumerate(backdrops):
            if not isinstance(bd_data, dict):
                continue
            uid = str(bd_data.get("uid") or f"legacy_{idx}")
            if uid in self._deleted_backdrop_uids:
                continue
            entry = dict(bd_data)
            entry["uid"] = uid
            self._saved_backdrops.setdefault(uid, entry)

    def _restore_matching_backdrops(self, seed_nodes: list[str]) -> None:
        loaded_names = set(self.nodes.keys())
        seed_set = set(seed_nodes)
        existing_uids = {bd.uid for bd in self.backdrops}

        for uid, bd_data in self._saved_backdrops.items():
            if uid in existing_uids or uid in self._deleted_backdrop_uids:
                continue
            members = [m for m in (bd_data.get("members") or []) if isinstance(m, str)]
            owner_seed = str(bd_data.get("owner_seed") or "")

            if members:
                matched = any(m in loaded_names for m in members)
            elif owner_seed:
                matched = (owner_seed in loaded_names) or (owner_seed in seed_set)
            else:
                box = QtCore.QRectF(
                    float(bd_data.get("x", 0.0)),
                    float(bd_data.get("y", 0.0)),
                    float(bd_data.get("w", 420.0)),
                    float(bd_data.get("h", 280.0)),
                )
                matched = any(
                    box.contains(
                        QtCore.QPointF(
                            n.pos().x() + NODE_WIDTH * 0.5,
                            n.pos().y() + n.total_height() * 0.5,
                        )
                    )
                    for n in self.nodes.values()
                )

            if not matched:
                continue

            bd = BackdropItem(
                title=str(bd_data.get("title", "Group")),
                color_hex=str(bd_data.get("color", theme.BACKDROP_PRESETS[0][1])),
                width=float(bd_data.get("w", 420.0)),
                height=float(bd_data.get("h", 280.0)),
                uid=uid,
                members=members,
                owner_seed=owner_seed,
            )
            bd.setPos(float(bd_data.get("x", 0.0)), float(bd_data.get("y", 0.0)))
            self.addItem(bd)
            self.backdrops.append(bd)

    def clear_graph(self, clear_saved: bool = False, persist: bool = True) -> None:
        if persist and not clear_saved and (self.nodes or self.backdrops):
            self.persist_layout_to_maya()
        else:
            self.snapshot_positions()
            self.snapshot_backdrops()
        self.cancel_wire_drag(notify=False)
        for w in list(self.wires):
            w.detach()
            self.removeItem(w)
        self.wires.clear()
        for n in list(self.nodes.values()):
            self.removeItem(n)
        self.nodes.clear()
        for bd in list(self.backdrops):
            self.removeItem(bd)
        self.backdrops.clear()
        if clear_saved:
            self._saved_positions.clear()
            self._saved_backdrops.clear()
            self._deleted_backdrop_uids.clear()
            self._current_seeds.clear()
            self._undo_restore_candidates.clear()
        if not getattr(self, "_suppress_empty_sel", False):
            self.node_selected.emit("")

    def load_network(
        self,
        seed_nodes: list[str],
        append: bool = False,
        include_upstream: bool = True,
        include_downstream: bool = True,
        persist_on_clear: bool = True,
    ) -> None:
        """Populate the graph from Maya scene connectivity around seed_nodes."""
        if not append:
            self.clear_graph(persist=persist_on_clear)
            self._current_seeds = list(seed_nodes)
        else:
            for s in seed_nodes:
                if s not in self._current_seeds:
                    self._current_seeds.append(s)
        self.restore_layout_from_maya()

        network = maya_bridge.get_network_for_nodes(
            seed_nodes,
            hide_place2d=self.hide_place2d,
            include_upstream=include_upstream,
            include_downstream=include_downstream,
        )
        node_infos = network.get("nodes", [])
        edges = network.get("edges", [])

        # Collect ports needed for active edges so connected ports are always shown
        edge_in_attrs: dict[str, set[str]] = defaultdict(set)
        edge_out_attrs: dict[str, set[str]] = defaultdict(set)
        for src_node, src_attr, dst_node, dst_attr in edges:
            src_top = maya_bridge._top_attr_name(src_node, src_attr)
            dst_top = maya_bridge._top_attr_name(dst_node, dst_attr)
            edge_out_attrs[src_node].add(src_top)
            edge_in_attrs[dst_node].add(dst_top)

        created_new: list[NodeItem] = []
        for info in node_infos:
            name = info["name"]
            ntype = info["node_type"]
            if name in self.nodes:
                continue
            extra_in, extra_out = self._extra_ports.get(name, (set(), set()))
            merged_in = extra_in | edge_in_attrs.get(name, set())
            merged_out = extra_out | edge_out_attrs.get(name, set())
            in_specs, out_specs = self.catalog.get_smart_ports(ntype, merged_in, merged_out)
            entry = self.catalog.get_entry(ntype)
            category = entry.category if entry else "Utility"

            item = NodeItem(
                name,
                ntype,
                category,
                in_specs,
                out_specs,
                display_mode=self.default_display_mode,
                connected_in=edge_in_attrs.get(name),
                connected_out=edge_out_attrs.get(name),
            )
            self.addItem(item)
            self.nodes[name] = item
            if name in self._saved_positions:
                px, py = self._saved_positions[name]
                item.setPos(px, py)
            else:
                created_new.append(item)

        if append:
            all_edges = maya_bridge.get_edges_between_nodes(set(self.nodes.keys()))
            self._ensure_ports_for_edges(all_edges)
            self._sync_connected_attrs_from_edges(all_edges)
            self._rebuild_wires(all_edges)
        else:
            self._rebuild_wires(edges)

        if created_new:
            self.auto_layout(only_nodes=[n.node_name for n in created_new] if len(created_new) < len(self.nodes) else None)
        self._restore_matching_backdrops(seed_nodes)
        self.status_message.emit(f"Graphed {len(self.nodes)} nodes, {len(self.wires)} connections")

    def load_exact_nodes(
        self,
        node_names: list[str],
        seeds: list[str] | None = None,
        default_display_mode: int | None = None,
        node_modes: dict[str, int] | None = None,
        pinned_ports: dict[str, list[list[str]]] | None = None,
        extra_ports: dict[str, list[list[str]]] | None = None,
    ) -> bool:
        """Restore exact graphed nodes, modes, pinned ports, layout, and wires from saved session."""
        import maya.cmds as cmds

        seen: set[str] = set()
        existing: list[str] = []
        for n in node_names:
            if n and n not in seen and maya_bridge._node_exists(n):
                seen.add(n)
                existing.append(n)
        if not existing:
            return False

        self.clear_graph(persist=False)
        self.restore_layout_from_maya()

        valid_seeds = [s for s in (seeds or []) if s and maya_bridge._node_exists(s)]
        self._current_seeds = valid_seeds if valid_seeds else list(existing)
        if default_display_mode in (DISPLAY_COMPACT, DISPLAY_CONNECTED, DISPLAY_FULL):
            self.default_display_mode = int(default_display_mode)

        if isinstance(extra_ports, dict):
            for k, pair in extra_ports.items():
                if k in seen and isinstance(pair, (list, tuple)) and len(pair) >= 2:
                    self._extra_ports[k] = (set(pair[0]), set(pair[1]))

        edges = maya_bridge.get_edges_between_nodes(seen)
        edge_in_attrs: dict[str, set[str]] = defaultdict(set)
        edge_out_attrs: dict[str, set[str]] = defaultdict(set)
        for src_node, src_attr, dst_node, dst_attr in edges:
            edge_out_attrs[src_node].add(maya_bridge._top_attr_name(src_node, src_attr))
            edge_in_attrs[dst_node].add(maya_bridge._top_attr_name(dst_node, dst_attr))

        mode_map = node_modes if isinstance(node_modes, dict) else {}
        pin_map = pinned_ports if isinstance(pinned_ports, dict) else {}
        created_new: list[NodeItem] = []

        for name in existing:
            ntype = cmds.nodeType(name)
            ex_in, ex_out = self._extra_ports.get(name, (set(), set()))
            merged_in = ex_in | edge_in_attrs.get(name, set())
            merged_out = ex_out | edge_out_attrs.get(name, set())
            in_specs, out_specs = self.catalog.get_smart_ports(ntype, merged_in, merged_out)
            entry = self.catalog.get_entry(ntype)
            category = entry.category if entry else "Utility"

            node_mode = mode_map.get(name, self.default_display_mode)
            if node_mode not in (DISPLAY_COMPACT, DISPLAY_CONNECTED, DISPLAY_FULL):
                node_mode = self.default_display_mode

            item = NodeItem(
                name,
                ntype,
                category,
                in_specs,
                out_specs,
                display_mode=node_mode,
                connected_in=edge_in_attrs.get(name),
                connected_out=edge_out_attrs.get(name),
            )
            pins = pin_map.get(name)
            if isinstance(pins, (list, tuple)) and len(pins) >= 2:
                item._pinned_in_ports = set(pins[0])
                item._pinned_out_ports = set(pins[1])
                if item._pinned_in_ports or item._pinned_out_ports:
                    item.rebuild_ports()

            self.addItem(item)
            self.nodes[name] = item
            if name in self._saved_positions:
                px, py = self._saved_positions[name]
                item.setPos(px, py)
            else:
                created_new.append(item)

        self._ensure_ports_for_edges(edges)
        self._sync_connected_attrs_from_edges(edges)
        self._rebuild_wires(edges)

        if created_new:
            self.auto_layout(
                only_nodes=[n.node_name for n in created_new] if len(created_new) < len(self.nodes) else None
            )
        self._restore_matching_backdrops(self._current_seeds or existing)
        self.status_message.emit(f"Restored {len(self.nodes)} nodes, {len(self.wires)} connections")
        return True

    def _ensure_ports_for_edges(self, edges: list[tuple[str, str, str, str]]) -> None:
        for src_node, src_attr, dst_node, dst_attr in edges:
            src_item = self.nodes.get(src_node)
            if src_item is not None and (
                src_item.get_port(src_attr, "out") is None
                and src_item.get_port(maya_bridge._top_attr_name(src_node, src_attr), "out") is None
            ):
                self._ensure_port_exposed(src_item, src_attr, "out")
            dst_item = self.nodes.get(dst_node)
            if dst_item is not None and (
                dst_item.get_port(dst_attr, "in") is None
                and dst_item.get_port(maya_bridge._top_attr_name(dst_node, dst_attr), "in") is None
            ):
                self._ensure_port_exposed(dst_item, dst_attr, "in")

    def add_existing_node_at(
        self,
        node_name: str,
        scene_pos: QtCore.QPointF,
        include_network: bool = False,
    ) -> NodeItem | None:
        """Append an existing Maya node (or its full network) into the current graph without clearing."""
        if not node_name or not maya_bridge._node_exists(node_name):
            return None

        if include_network:
            self.load_network([node_name], append=True)
            item = self.nodes.get(node_name)
            if item is not None:
                self.clearSelection()
                item.setSelected(True)
            return item

        existing = self.nodes.get(node_name)
        if existing is not None:
            self.clearSelection()
            existing.setSelected(True)
            self.status_message.emit(f"{node_name} is already in this graph")
            return existing

        drop_pos = QtCore.QPointF(scene_pos.x() - NODE_WIDTH * 0.5, scene_pos.y() - 20.0)
        item = self._add_single_node_item(node_name, drop_pos)
        if item is None:
            return None
        if node_name not in self._current_seeds:
            self._current_seeds.append(node_name)

        all_edges = maya_bridge.get_edges_between_nodes(set(self.nodes.keys()))
        self._ensure_ports_for_edges(all_edges)
        self._rebuild_wires(all_edges)

        self.clearSelection()
        item.setSelected(True)
        self.status_message.emit(f"Added {node_name} to graph (Shift+Drop to include full network)")
        return item

    def refresh_from_scene(self) -> None:
        """Re-sync currently displayed nodes and their upstream/downstream connections."""
        if not self.nodes and not self._current_seeds and not self._undo_restore_candidates:
            return
        self.snapshot_positions()
        prev_sel = [it.node_name for it in self.selectedItems() if isinstance(it, NodeItem)]
        seen: set[str] = set()
        existing_seeds: list[str] = []
        for candidate in list(self.nodes.keys()) + list(self._current_seeds) + list(self._undo_restore_candidates):
            if candidate and candidate not in seen and maya_bridge._node_exists(candidate):
                seen.add(candidate)
                existing_seeds.append(candidate)
        if not existing_seeds:
            self.clear_graph(persist=False)
            return
        self._suppress_empty_sel = True
        try:
            self.load_network(existing_seeds, append=False, persist_on_clear=False)
            if prev_sel:
                self.set_selection_deferred(True)
                for name in prev_sel:
                    item = self.nodes.get(name)
                    if item is not None:
                        item.setSelected(True)
                self.set_selection_deferred(False)
        finally:
            self._suppress_empty_sel = False

    def _rebuild_wires(self, edges: list[tuple[str, str, str, str]]) -> None:
        for w in list(self.wires):
            w.detach()
            self.removeItem(w)
        self.wires.clear()

        for src_node, src_attr, dst_node, dst_attr in edges:
            src_item = self.nodes.get(src_node)
            dst_item = self.nodes.get(dst_node)
            if not src_item or not dst_item:
                continue
            src_port = src_item.get_port(src_attr, "out")
            if src_port is None:
                src_port = src_item.get_port(maya_bridge._top_attr_name(src_node, src_attr), "out")
            dst_port = dst_item.get_port(dst_attr, "in")
            if dst_port is None:
                dst_port = dst_item.get_port(maya_bridge._top_attr_name(dst_node, dst_attr), "in")
            if src_port and dst_port:
                wire = WireItem(
                    src_port,
                    dst_port,
                    src_raw_attr=src_attr,
                    dst_raw_attr=dst_attr,
                    routing_mode=self.wire_routing_mode,
                )
                self.addItem(wire)
                self.wires.append(wire)

        for node_item in self.nodes.values():
            for p in node_item.all_ports():
                p.refresh_inline_state()
        self._assign_wire_lanes()

    def add_node_at(self, node_type: str, scene_pos: QtCore.QPointF, auto_connect_from: PortItem | None = None) -> NodeItem | None:
        is_shader = (self.catalog.get_entry(node_type) and self.catalog.get_entry(node_type).maya_kind == "shader")
        needs_p2d = node_type in maya_bridge.TEXTURE_2D_WITH_PLACE2D

        with maya_bridge.suppress_scene_monitor(), maya_bridge.undo_chunk(f"Create {node_type}"):
            node_name, sg_name = maya_bridge.create_shading_node(node_type, create_sg=bool(is_shader))
            p2d_name = maya_bridge.attach_place2d_to_texture(node_name) if needs_p2d else ""

        self.history.record_use(node_type)

        extra_in = ("uvCoord",) if needs_p2d else ()
        in_specs, out_specs = self.catalog.get_smart_ports(node_type, extra_inputs=extra_in)
        entry = self.catalog.get_entry(node_type)
        category = entry.category if entry else "Utility"

        item = NodeItem(
            node_name,
            node_type,
            category,
            in_specs,
            out_specs,
            display_mode=self.default_display_mode,
        )
        item.setPos(scene_pos)
        self.addItem(item)
        self.nodes[node_name] = item

        # Show attached place2dTexture node when Place2D is enabled
        if p2d_name and not self.hide_place2d and p2d_name not in self.nodes:
            p_in, p_out = self.catalog.get_smart_ports("place2dTexture")
            p_entry = self.catalog.get_entry("place2dTexture")
            p_item = NodeItem(
                p2d_name,
                "place2dTexture",
                p_entry.category if p_entry else "Utility",
                p_in,
                p_out,
                display_mode=self.default_display_mode,
                connected_out={"outUV"},
            )
            p_item.setPos(scene_pos.x() - 270.0, scene_pos.y())
            self.addItem(p_item)
            self.nodes[p2d_name] = p_item
            self._connect_items_wire_only(p_item, "outUV", item, "uvCoord")

        # Also show newly created shadingEngine if shader was created
        if sg_name and sg_name not in self.nodes:
            sg_in, sg_out = self.catalog.get_smart_ports("shadingEngine")
            sg_item = NodeItem(
                sg_name,
                "shadingEngine",
                "Shading Group",
                sg_in,
                sg_out,
                display_mode=self.default_display_mode,
                connected_in={"surfaceShader"},
            )
            sg_item.setPos(scene_pos.x() + 300.0, scene_pos.y())
            self.addItem(sg_item)
            self.nodes[sg_name] = sg_item
            self._connect_items_wire_only(item, "outColor", sg_item, "surfaceShader")

        # Auto-connect if dropped from a wire drag
        if auto_connect_from is not None:
            self._auto_connect_new_node(auto_connect_from, item)

        self.clearSelection()
        item.setSelected(True)
        self.status_message.emit(f"Created {node_name} ({node_type})")
        self.graph_mutated.emit()
        return item

    def _connect_items_wire_only(self, src_item: NodeItem, src_attr: str, dst_item: NodeItem, dst_attr: str) -> None:
        if src_item.get_port(src_attr, "out") is None:
            src_item._connected_out_attrs.add(src_attr)
            src_item.rebuild_ports()
        if dst_item.get_port(dst_attr, "in") is None:
            dst_item._connected_in_attrs.add(dst_attr)
            dst_item.rebuild_ports()
        sp = src_item.get_port(src_attr, "out")
        dp = dst_item.get_port(dst_attr, "in")
        if sp and dp:
            w = WireItem(sp, dp, routing_mode=self.wire_routing_mode)
            self.addItem(w)
            self.wires.append(w)
            sp.refresh_inline_state()
            dp.refresh_inline_state()
            self._sync_node_connected_ports([src_item, dst_item])
            self._assign_wire_lanes()

    def _auto_connect_new_node(self, origin_port: PortItem, new_item: NodeItem) -> None:
        if origin_port.direction == "out":
            # Prefer matching data type, else first input port
            target_spec = next(
                (p for p in new_item.in_port_specs if p.data_type == origin_port.data_type),
                new_item.in_port_specs[0] if new_item.in_port_specs else None,
            )
            if target_spec is not None:
                target_port = new_item.input_ports.get(target_spec.name)
                if target_port is None:
                    new_item._connected_in_attrs.add(target_spec.name)
                    new_item.rebuild_ports()
                    target_port = new_item.input_ports.get(target_spec.name)
                if target_port is not None:
                    self.perform_connection(origin_port, target_port)
        else:
            target_spec = next(
                (p for p in new_item.out_port_specs if p.data_type == origin_port.data_type),
                new_item.out_port_specs[0] if new_item.out_port_specs else None,
            )
            if target_spec is not None:
                target_port = new_item.output_ports.get(target_spec.name)
                if target_port is None:
                    new_item._connected_out_attrs.add(target_spec.name)
                    new_item.rebuild_ports()
                    target_port = new_item.output_ports.get(target_spec.name)
                if target_port is not None:
                    self.perform_connection(target_port, origin_port)

    def is_wiring(self) -> bool:
        return self._drag_port is not None

    def _clear_snap_highlight(self) -> None:
        if self._snap_port is not None:
            old = self._snap_port
            self._snap_port = None
            old._snap_highlight = False
            old.node_item._invalidate_bake()

    def cancel_wire_drag(self, notify: bool = True) -> None:
        self._clear_snap_highlight()
        was_active = self._drag_port is not None
        self._drag_port = None
        self._wire_sticky = False
        if self._temp_wire is not None:
            self.removeItem(self._temp_wire)
            self._temp_wire = None
        if notify and was_active:
            self.status_message.emit("Connection cancelled")

    def start_wire_drag(
        self,
        port: PortItem,
        scene_pos: QtCore.QPointF | None = None,
        sticky: bool = False,
    ) -> None:
        self.cancel_wire_drag(notify=False)
        self._drag_port = port
        self._wire_sticky = sticky
        self._wire_start_scene_pos = scene_pos if scene_pos is not None else port.socket_scene_pos()
        self._temp_wire = TempWireItem(port.socket_scene_pos(), theme.get_port_color(port.data_type), port.direction)
        self.addItem(self._temp_wire)
        if scene_pos is not None:
            self.update_wire_drag(scene_pos)
        target_kind = "input" if port.direction == "out" else "output"
        self.status_message.emit(
            f"Connecting {port.node_item.node_name}.{port.name} — move near a compatible {target_kind} to snap, or click empty space to cancel"
        )

    def _find_snap_target(self, scene_pos: QtCore.QPointF, origin: PortItem) -> PortItem | None:
        want_dir = "in" if origin.direction == "out" else "out"
        best_port: PortItem | None = None
        best_score = float("inf")

        for node_item in self.nodes.values():
            if node_item is origin.node_item:
                continue

            candidates: list[PortItem] = []
            other_port = node_item.other_in_port if want_dir == "in" else node_item.other_out_port
            candidates.append(other_port)

            if not node_item.collapsed:
                ports = node_item.input_ports.values() if want_dir == "in" else node_item.output_ports.values()
                candidates.extend(ports)

            for p in candidates:
                tier = port_compatibility_tier(origin.data_type, p.data_type, is_other=p.is_other_port)
                if tier is None:
                    continue

                sp = p.socket_scene_pos()
                d = math.hypot(sp.x() - scene_pos.x(), sp.y() - scene_pos.y())

                # Allow snapping when cursor is over the port row itself or within magnetic radius
                in_row = False
                if not p.is_other_port:
                    local_pos = node_item.mapFromScene(scene_pos)
                    in_row = p._row_rect.contains(local_pos)

                if tier == 0:
                    max_r = 34.0
                    penalty = 0.0
                elif tier == 1:
                    max_r = 26.0
                    penalty = 10.0
                else:
                    max_r = 28.0
                    penalty = 6.0

                if d <= max_r or in_row:
                    score = min(d, max_r) + penalty
                    if score < best_score:
                        best_score = score
                        best_port = p
        return best_port

    def update_wire_drag(self, scene_pos: QtCore.QPointF) -> None:
        if self._drag_port is None or self._temp_wire is None:
            return
        snap_target = self._find_snap_target(scene_pos, self._drag_port)
        if snap_target is not self._snap_port:
            self._clear_snap_highlight()
            self._snap_port = snap_target
            if snap_target is not None:
                snap_target._snap_highlight = True
                snap_target.node_item._invalidate_bake()

        if snap_target is not None:
            self._temp_wire.set_end_pos(snap_target.socket_scene_pos(), snapped=True)
        else:
            self._temp_wire.set_end_pos(scene_pos, snapped=False)

    def _complete_port_connection(
        self,
        origin: PortItem,
        target: PortItem,
        scene_pos: QtCore.QPointF,
        view: "GraphView",
    ) -> None:
        if target.is_other_port:
            gpos = view.mapToGlobal(view.mapFromScene(scene_pos))
            self.handle_other_port_click(
                target.node_item,
                target.direction,
                gpos,
                connect_from=origin,
                view=view,
            )
            return

        src_p, dst_p = (origin, target) if origin.direction == "out" else (target, origin)
        options = maya_bridge.get_channel_picker_options(
            src_p.node_item.node_name,
            src_p.name,
            dst_p.node_item.node_name,
            dst_p.name,
        )
        if options:
            menu = QtWidgets.QMenu(view)
            for actual_attr, label in options:
                act = QAction(label, menu)
                act.triggered.connect(
                    lambda _=False, a=actual_attr, sp=src_p, dp=dst_p: self.perform_connection(
                        sp, dp, src_attr_override=a
                    )
                )
                menu.addAction(act)
            gpos = view.mapToGlobal(view.mapFromScene(scene_pos))

            def _open_menu(m=menu, gp=gpos, v=view) -> None:
                if not shiboken.isValid(v):
                    return
                if hasattr(m, "exec"):
                    m.exec(gp)
                else:
                    m.exec_(gp)

            QtCore.QTimer.singleShot(0, _open_menu)
        else:
            self.perform_connection(src_p, dst_p)

    def handle_wire_release(self, scene_pos: QtCore.QPointF, view: "GraphView") -> None:
        if self._drag_port is None:
            return
        self.update_wire_drag(scene_pos)
        origin = self._drag_port
        target = self._snap_port

        drag_dist = math.hypot(
            scene_pos.x() - self._wire_start_scene_pos.x(),
            scene_pos.y() - self._wire_start_scene_pos.y(),
        )
        # If user deliberately dragged onto a snapped target, complete right away
        if not self._wire_sticky and target is not None and drag_dist >= 12.0:
            self.cancel_wire_drag(notify=False)
            self._complete_port_connection(origin, target, scene_pos, view)
            return

        # Otherwise switch into sticky mode: wire stays attached to mouse until next click
        self._wire_sticky = True

    def handle_sticky_wire_click(self, scene_pos: QtCore.QPointF, view: "GraphView") -> None:
        if self._drag_port is None:
            return
        self.update_wire_drag(scene_pos)
        origin = self._drag_port
        target = self._snap_port

        if target is not None:
            self.cancel_wire_drag(notify=False)
            self._complete_port_connection(origin, target, scene_pos, view)
            return

        # Clicked in empty space or non-compatible area -> cancel wiring
        self.cancel_wire_drag(notify=True)

    def _ensure_port_exposed(self, node_item: NodeItem, attr_name: str, direction: str) -> PortItem | None:
        """Expose attr_name (or its parent compound + expanded child) on node_item and return its PortItem."""
        ports = node_item.input_ports if direction == "in" else node_item.output_ports
        if attr_name in ports:
            return ports[attr_name]

        # Check if attr_name is a child of an already-known or hidden compound attribute
        all_in, all_out = self.catalog.get_all_connectable_attrs(node_item.node_type)
        all_specs = all_in if direction == "in" else all_out
        top_attr = attr_name
        is_child = False
        for spec in all_specs:
            if spec.name == attr_name:
                break
            if any(ch.name == attr_name for ch in spec.children):
                top_attr = spec.name
                is_child = True
                break

        ex_in, ex_out = self._extra_ports.setdefault(node_item.node_name, (set(), set()))
        if direction == "in":
            ex_in.add(top_attr)
        else:
            ex_out.add(top_attr)

        if is_child:
            node_item._expanded_ports.add((direction, top_attr))

        current_edges = [
            (
                w.src_port.node_item.node_name,
                w.src_raw_attr,
                w.dst_port.node_item.node_name,
                w.dst_raw_attr,
            )
            for w in self.wires
        ]
        connected_in = {
            maya_bridge._top_attr_name(d, da)
            for _, _, d, da in current_edges
            if d == node_item.node_name
        }
        connected_out = {
            maya_bridge._top_attr_name(s, sa)
            for s, sa, _, _ in current_edges
            if s == node_item.node_name
        }
        in_specs, out_specs = self.catalog.get_smart_ports(
            node_item.node_type, ex_in | connected_in, ex_out | connected_out
        )
        node_item.in_port_specs = in_specs
        node_item.out_port_specs = out_specs
        node_item.pin_port(top_attr, direction)
        if node_item.display_mode == DISPLAY_COMPACT:
            node_item.display_mode = DISPLAY_CONNECTED
        node_item.rebuild_ports()
        self._rebuild_wires(current_edges)

        ports = node_item.input_ports if direction == "in" else node_item.output_ports
        return ports.get(attr_name) or ports.get(top_attr)

    def handle_other_port_click(
        self,
        node_item: NodeItem,
        direction: str,
        screen_pos: QtCore.QPoint,
        connect_from: PortItem | None = None,
        view: "GraphView | None" = None,
    ) -> None:
        exposed_attrs = set(node_item.input_ports.keys() if direction == "in" else node_item.output_ports.keys())
        source_dtype = connect_from.data_type if connect_from is not None else None

        def on_choose(attr_name: str) -> None:
            chosen_port = self._ensure_port_exposed(node_item, attr_name, direction)
            if chosen_port is None:
                return
            if connect_from is not None:
                src_p, dst_p = (connect_from, chosen_port) if connect_from.direction == "out" else (chosen_port, connect_from)
                options = maya_bridge.get_channel_picker_options(
                    src_p.node_item.node_name,
                    src_p.name,
                    dst_p.node_item.node_name,
                    dst_p.name,
                )
                if options and view is not None:
                    menu = QtWidgets.QMenu(view)
                    for actual_attr, label in options:
                        act = QAction(label, menu)
                        act.triggered.connect(
                            lambda _=False, a=actual_attr, sp=src_p, dp=dst_p: self.perform_connection(
                                sp, dp, src_attr_override=a
                            )
                        )
                        menu.addAction(act)

                    def _open_other_menu(m=menu, gp=screen_pos, v=view) -> None:
                        if not shiboken.isValid(v):
                            return
                        if hasattr(m, "exec"):
                            m.exec(gp)
                        else:
                            m.exec_(gp)

                    QtCore.QTimer.singleShot(0, _open_other_menu)
                else:
                    self.perform_connection(src_p, dst_p)
            else:
                self.start_wire_drag(chosen_port, sticky=True)

        parent_w = view or (self.views()[0] if self.views() else None)
        popup = OtherAttrPickerPopup(
            self.catalog,
            node_name=node_item.node_name,
            node_type=node_item.node_type,
            direction=direction,
            source_data_type=source_dtype,
            exposed_attrs=exposed_attrs,
            on_choose_attr=on_choose,
            parent=parent_w,
        )
        popup.move(screen_pos)
        popup.show()

    def _remove_wires_for_input(self, dst_port: PortItem) -> None:
        ports_to_clear = [dst_port]
        node_item = dst_port.node_item
        for ch in dst_port.spec.children:
            cp = node_item.input_ports.get(ch.name)
            if cp is not None:
                ports_to_clear.append(cp)
        if dst_port.spec.parent_name:
            pp = node_item.input_ports.get(dst_port.spec.parent_name)
            if pp is not None:
                for w in list(pp.wires):
                    if w.dst_raw_attr == dst_port.spec.parent_name:
                        w.detach()
                        if w in self.wires:
                            self.wires.remove(w)
                        self.removeItem(w)

        for p in ports_to_clear:
            for w in list(p.wires):
                w.detach()
                if w in self.wires:
                    self.wires.remove(w)
                self.removeItem(w)

    def perform_connection(
        self,
        src_port: PortItem,
        dst_port: PortItem,
        src_attr_override: str | None = None,
    ) -> bool:
        actual_src_attr = src_attr_override or src_port.name
        with maya_bridge.suppress_scene_monitor():
            ok, msg = maya_bridge.connect_plugs(
                src_port.node_item.node_name,
                actual_src_attr,
                dst_port.node_item.node_name,
                dst_port.name,
            )
            self.status_message.emit(msg)
            if not ok:
                return False

            self._remove_wires_for_input(dst_port)
            wire = WireItem(
                src_port,
                dst_port,
                src_raw_attr=actual_src_attr,
                dst_raw_attr=dst_port.name,
                routing_mode=self.wire_routing_mode,
            )
            self.addItem(wire)
            self.wires.append(wire)
            src_port.refresh_inline_state()
            dst_port.refresh_inline_state()
            self._sync_node_connected_ports([src_port.node_item, dst_port.node_item])
            self._assign_wire_lanes()
        self.plug_edited.emit(dst_port.node_item.node_name)
        self.graph_mutated.emit()
        return True

    def _add_single_node_item(
        self,
        node_name: str,
        pos: QtCore.QPointF,
        extra_in: set[str] | None = None,
        extra_out: set[str] | None = None,
    ) -> NodeItem | None:
        import maya.cmds as cmds

        if node_name in self.nodes:
            return self.nodes[node_name]
        if not maya_bridge._node_exists(node_name):
            return None
        ntype = cmds.nodeType(node_name)
        ex_in, ex_out = self._extra_ports.get(node_name, (set(), set()))
        merged_in = set(ex_in) | set(extra_in or ())
        merged_out = set(ex_out) | set(extra_out or ())
        in_specs, out_specs = self.catalog.get_smart_ports(ntype, merged_in, merged_out)
        entry = self.catalog.get_entry(ntype)
        category = entry.category if entry else "Utility"
        item = NodeItem(
            node_name,
            ntype,
            category,
            in_specs,
            out_specs,
            display_mode=self.default_display_mode,
        )
        item.setPos(pos)
        self.addItem(item)
        self.nodes[node_name] = item
        self._saved_positions[node_name] = (pos.x(), pos.y())
        return item

    def sync_connection_wire(
        self,
        src_node: str,
        src_attr: str,
        dst_node: str,
        dst_attr: str,
    ) -> None:
        """Incrementally sync one connection in the graph without clearing or writing fileInfo."""
        dst_item = self.nodes.get(dst_node)
        if dst_item is None:
            return
        src_item = self.nodes.get(src_node)
        if src_item is None:
            src_top = maya_bridge._top_attr_name(src_node, src_attr)
            pos = QtCore.QPointF(dst_item.pos().x() - (NODE_WIDTH + 90.0), dst_item.pos().y())
            src_item = self._add_single_node_item(src_node, pos, extra_out={src_top})
            if src_item is None:
                return

        sp = self._ensure_port_exposed(src_item, src_attr, "out")
        if sp is None:
            sp = src_item.get_port(maya_bridge._top_attr_name(src_node, src_attr), "out")
        dp = self._ensure_port_exposed(dst_item, dst_attr, "in")
        if dp is None:
            dp = dst_item.get_port(maya_bridge._top_attr_name(dst_node, dst_attr), "in")
        if not sp or not dp:
            return

        # Re-fetch after potential rebuild_ports inside _ensure_port_exposed
        sp = src_item.get_port(src_attr, "out") or src_item.get_port(maya_bridge._top_attr_name(src_node, src_attr), "out")
        dp = dst_item.get_port(dst_attr, "in") or dst_item.get_port(maya_bridge._top_attr_name(dst_node, dst_attr), "in")
        if not sp or not dp:
            return

        self._remove_wires_for_input(dp)
        wire = WireItem(
            sp,
            dp,
            src_raw_attr=src_attr,
            dst_raw_attr=dst_attr,
            routing_mode=self.wire_routing_mode,
        )
        self.addItem(wire)
        self.wires.append(wire)
        sp.refresh_inline_state()
        dp.refresh_inline_state()
        self._sync_node_connected_ports([src_item, dst_item])
        self._assign_wire_lanes()

    def sync_input_disconnected(self, dst_node: str, dst_attr: str) -> None:
        """Incrementally remove wire(s) feeding dst_node.dst_attr without rebuilding the graph."""
        dst_item = self.nodes.get(dst_node)
        if dst_item is None:
            return
        dp = dst_item.get_port(dst_attr, "in") or dst_item.get_port(
            maya_bridge._top_attr_name(dst_node, dst_attr), "in"
        )
        if dp is None:
            return
        self._remove_wires_for_input(dp)
        dp.refresh_inline_state()
        self._sync_node_connected_ports([dst_item])
        self._assign_wire_lanes()

    def sync_mapped_texture_nodes(
        self,
        created_nodes: list[str],
        dst_node: str,
        dst_attr: str,
    ) -> None:
        """Incrementally add newly mapped texture chain nodes and their wires."""
        import maya.cmds as cmds

        dst_item = self.nodes.get(dst_node)
        if dst_item is None or not created_nodes:
            return

        base_pos = dst_item.pos()
        has_bump = any(
            maya_bridge._node_exists(n) and cmds.nodeType(n) != "file" and cmds.nodeType(n) != "place2dTexture"
            for n in created_nodes
        )
        for n in created_nodes:
            if not maya_bridge._node_exists(n) or n in self.nodes:
                continue
            ntype = cmds.nodeType(n)
            if self.hide_place2d and ntype == "place2dTexture":
                continue
            if ntype == "place2dTexture":
                x_off = -(NODE_WIDTH + 90.0) * (3 if has_bump else 2)
            elif ntype == "file":
                x_off = -(NODE_WIDTH + 90.0) * (2 if has_bump else 1)
            else:
                x_off = -(NODE_WIDTH + 90.0)
            self._add_single_node_item(n, QtCore.QPointF(base_pos.x() + x_off, base_pos.y()))

        # Wire all newly created connections cleanly
        check_targets = [n for n in created_nodes if n in self.nodes]
        if dst_node not in check_targets:
            check_targets.append(dst_node)
        for target in check_targets:
            pairs = cmds.listConnections(target, source=True, destination=False, plugs=True, connections=True) or []
            p2d_wired: set[str] = set()
            for i in range(0, len(pairs), 2):
                d_plug, s_plug = pairs[i], pairs[i + 1]
                s_node, s_attr = s_plug.split(".", 1)
                d_attr = d_plug.split(".", 1)[1]
                if s_node not in self.nodes:
                    continue
                if cmds.nodeType(s_node) == "place2dTexture":
                    s_top = maya_bridge._top_attr_name(s_node, s_attr)
                    d_top = maya_bridge._top_attr_name(target, d_attr)
                    if s_top in maya_bridge.PLACE2D_REDUNDANT_ATTRS or d_top in maya_bridge.PLACE2D_REDUNDANT_ATTRS:
                        continue
                    if s_node in p2d_wired:
                        continue
                    p2d_wired.add(s_node)
                self.sync_connection_wire(s_node, s_attr, target, d_attr)

    def duplicate_selected(self, offset: tuple[float, float] = (45.0, 45.0)) -> list[NodeItem]:
        """Duplicate selected nodes in Maya + graph, preserving internal connections."""
        sel_nodes = [it for it in self.selectedItems() if isinstance(it, NodeItem)]
        if not sel_nodes:
            return []
        return self._duplicate_node_list(
            [(n.node_name, n.pos().x(), n.pos().y()) for n in sel_nodes],
            offset=offset,
        )

    def copy_selected(self) -> None:
        sel_nodes = [it for it in self.selectedItems() if isinstance(it, NodeItem)]
        if not sel_nodes:
            return
        self._clipboard_nodes = [(n.node_name, n.pos().x(), n.pos().y()) for n in sel_nodes]
        self.status_message.emit(f"Copied {len(self._clipboard_nodes)} node(s)")

    def paste_clipboard(self, target_scene_pos: QtCore.QPointF | None = None) -> list[NodeItem]:
        if not self._clipboard_nodes:
            return []
        if target_scene_pos is not None:
            min_x = min(x for _, x, _ in self._clipboard_nodes)
            min_y = min(y for _, _, y in self._clipboard_nodes)
            offset = (target_scene_pos.x() - min_x, target_scene_pos.y() - min_y)
        else:
            offset = (50.0, 50.0)
        return self._duplicate_node_list(self._clipboard_nodes, offset=offset)

    def _duplicate_node_list(
        self,
        items_info: list[tuple[str, float, float]],
        offset: tuple[float, float],
    ) -> list[NodeItem]:
        import maya.cmds as cmds

        names = [n for n, _, _ in items_info]
        with maya_bridge.suppress_scene_monitor():
            new_names, old_to_new = maya_bridge.duplicate_graph_nodes(names)
        if not new_names:
            return []

        pos_map = {n: (x, y) for n, x, y in items_info}
        created_items: list[NodeItem] = []
        self.clearSelection()

        for old_name, new_name in old_to_new.items():
            ntype = cmds.nodeType(new_name)
            in_specs, out_specs = self.catalog.get_smart_ports(ntype)
            entry = self.catalog.get_entry(ntype)
            category = entry.category if entry else "Utility"
            item = NodeItem(
                new_name,
                ntype,
                category,
                in_specs,
                out_specs,
                display_mode=self.default_display_mode,
            )
            ox, oy = pos_map.get(old_name, (0.0, 0.0))
            item.setPos(ox + offset[0], oy + offset[1])
            self.addItem(item)
            self.nodes[new_name] = item
            item.setSelected(True)
            created_items.append(item)

        # Wire internal edges among newly created duplicates
        net = maya_bridge.get_network_for_nodes(new_names, max_depth=1, hide_place2d=self.hide_place2d)
        new_set = set(new_names)
        internal_edges = [e for e in net.get("edges", []) if e[0] in new_set and e[2] in new_set]
        self._sync_connected_attrs_from_edges(internal_edges, target_items=created_items)
        for src_n, s_attr, dst_n, d_attr in internal_edges:
            si = self.nodes.get(src_n)
            di = self.nodes.get(dst_n)
            if si and di:
                sp = si.get_port(s_attr, "out") or si.get_port(maya_bridge._top_attr_name(src_n, s_attr), "out")
                dp = di.get_port(d_attr, "in") or di.get_port(maya_bridge._top_attr_name(dst_n, d_attr), "in")
                if sp and dp:
                    w = WireItem(
                        sp,
                        dp,
                        src_raw_attr=s_attr,
                        dst_raw_attr=d_attr,
                        routing_mode=self.wire_routing_mode,
                    )
                    self.addItem(w)
                    self.wires.append(w)

        self._sync_node_connected_ports(created_items)
        self._assign_wire_lanes()
        self.status_message.emit(f"Duplicated {len(created_items)} node(s)")
        self.graph_mutated.emit()
        return created_items

    def import_dropped_images(self, paths: list[str], scene_pos: QtCore.QPointF) -> list[str]:
        """Create file + place2dTexture nodes for dropped image files at scene_pos."""
        created_files: list[str] = []
        self.clearSelection()
        y_off = 0.0
        with maya_bridge.suppress_scene_monitor(), maya_bridge.undo_chunk("Drop Textures"):
            for path in paths:
                fnode, p2d = maya_bridge.create_file_texture_node(path, auto_colorspace=True)
                created_files.append(fnode)

                f_in, f_out = self.catalog.get_smart_ports("file", extra_inputs=("uvCoord",))
                f_entry = self.catalog.get_entry("file")
                f_item = NodeItem(
                    fnode,
                    "file",
                    f_entry.category if f_entry else "Texture",
                    f_in,
                    f_out,
                    display_mode=self.default_display_mode,
                    connected_in={"uvCoord"} if not self.hide_place2d else None,
                )
                f_item.setPos(scene_pos.x(), scene_pos.y() + y_off)
                self.addItem(f_item)
                self.nodes[fnode] = f_item
                f_item.setSelected(True)

                if not self.hide_place2d:
                    p_in, p_out = self.catalog.get_smart_ports("place2dTexture")
                    p_entry = self.catalog.get_entry("place2dTexture")
                    p_item = NodeItem(
                        p2d,
                        "place2dTexture",
                        p_entry.category if p_entry else "Utility",
                        p_in,
                        p_out,
                        display_mode=self.default_display_mode,
                        connected_out={"outUV"},
                    )
                    p_item.setPos(scene_pos.x() - 270.0, scene_pos.y() + y_off)
                    self.addItem(p_item)
                    self.nodes[p2d] = p_item
                    self._connect_items_wire_only(p_item, "outUV", f_item, "uvCoord")

                y_off += max(150.0, f_item.total_height() + 26.0)

        self._assign_wire_lanes()
        self.history.record_use("file")
        self.status_message.emit(f"Imported {len(created_files)} texture(s)")
        self.graph_mutated.emit()
        return created_files

    def cut_wires_along_line(self, p1: QtCore.QPointF, p2: QtCore.QPointF) -> int:
        cut_path = QtGui.QPainterPath(p1)
        cut_path.lineTo(p2)
        to_cut = [w for w in self.wires if w.path().intersects(cut_path)]
        if not to_cut:
            return 0
        affected: set[NodeItem] = set()
        with maya_bridge.suppress_scene_monitor(), maya_bridge.undo_chunk("Cut Wires"):
            for w in to_cut:
                affected.add(w.src_port.node_item)
                affected.add(w.dst_port.node_item)
                maya_bridge.disconnect_plug(
                    w.src_port.node_item.node_name,
                    w.src_raw_attr,
                    w.dst_port.node_item.node_name,
                    w.dst_raw_attr,
                )
                w.detach()
                if w in self.wires:
                    self.wires.remove(w)
                self.removeItem(w)
                w.src_port.refresh_inline_state()
                w.dst_port.refresh_inline_state()
        self._sync_node_connected_ports(list(affected))
        self._assign_wire_lanes()
        self.status_message.emit(f"Cut {len(to_cut)} wire(s)")
        self.graph_mutated.emit()
        return len(to_cut)

    def delete_selected(self) -> None:
        sel = self.selectedItems()
        if not sel:
            return

        sel_wires = [it for it in sel if isinstance(it, WireItem)]
        sel_nodes = [it for it in sel if isinstance(it, NodeItem)]
        sel_bds = [it for it in sel if isinstance(it, BackdropItem)]
        affected: set[NodeItem] = set()

        if sel_wires:
            with maya_bridge.suppress_scene_monitor(), maya_bridge.undo_chunk("Disconnect Wires"):
                for w in sel_wires:
                    affected.add(w.src_port.node_item)
                    affected.add(w.dst_port.node_item)
                    maya_bridge.disconnect_plug(
                        w.src_port.node_item.node_name,
                        w.src_raw_attr,
                        w.dst_port.node_item.node_name,
                        w.dst_raw_attr,
                    )
                    w.detach()
                    if w in self.wires:
                        self.wires.remove(w)
                    self.removeItem(w)
                    w.src_port.refresh_inline_state()
                    w.dst_port.refresh_inline_state()

        if sel_nodes:
            names = [n.node_name for n in sel_nodes]
            for n in sel_nodes:
                p = n.pos()
                self._saved_positions[n.node_name] = (p.x(), p.y())
                if n.node_name not in self._undo_restore_candidates:
                    self._undo_restore_candidates.append(n.node_name)
            if len(self._undo_restore_candidates) > 40:
                self._undo_restore_candidates = self._undo_restore_candidates[-40:]
            with maya_bridge.suppress_scene_monitor():
                deleted_count = maya_bridge.delete_nodes(names)
            for n in sel_nodes:
                if not maya_bridge._node_exists(n.node_name):
                    for p in n.all_ports():
                        for w in list(p.wires):
                            affected.add(w.src_port.node_item)
                            affected.add(w.dst_port.node_item)
                            w.detach()
                            if w in self.wires:
                                self.wires.remove(w)
                            self.removeItem(w)
                    self.nodes.pop(n.node_name, None)
                    self.removeItem(n)
            self.status_message.emit(f"Deleted {deleted_count} node(s)")

        live_affected = [n for n in affected if n.node_name in self.nodes]
        if live_affected:
            self._sync_node_connected_ports(live_affected)
            self._assign_wire_lanes()

        for bd in sel_bds:
            self._deleted_backdrop_uids.add(bd.uid)
            self._saved_backdrops.pop(bd.uid, None)
            if bd in self.backdrops:
                self.backdrops.remove(bd)
            self.removeItem(bd)
        if sel_bds:
            self.persist_layout_to_maya()

        self.graph_mutated.emit()

    def open_port_picker(self, node_item: NodeItem, screen_pos: QtCore.QPoint) -> None:
        exposed_in = set(node_item.input_ports.keys())
        exposed_out = set(node_item.output_ports.keys())

        def on_toggle(attr_name: str, direction: str, checked: bool) -> None:
            ex_in, ex_out = self._extra_ports.setdefault(node_item.node_name, (set(), set()))
            if direction == "in":
                ex_in.add(attr_name) if checked else ex_in.discard(attr_name)
            else:
                ex_out.add(attr_name) if checked else ex_out.discard(attr_name)

            # Rebuild node ports while preserving wires
            current_edges = [
                (
                    w.src_port.node_item.node_name,
                    w.src_raw_attr,
                    w.dst_port.node_item.node_name,
                    w.dst_raw_attr,
                )
                for w in self.wires
            ]
            # Never hide currently connected ports
            connected_in = {
                maya_bridge._top_attr_name(d, da)
                for _, _, d, da in current_edges
                if d == node_item.node_name
            }
            connected_out = {
                maya_bridge._top_attr_name(s, sa)
                for s, sa, _, _ in current_edges
                if s == node_item.node_name
            }
            if checked:
                in_specs, out_specs = self.catalog.get_smart_ports(
                    node_item.node_type, ex_in | connected_in, ex_out | connected_out
                )
            else:
                # Filter out unchecked port if not connected
                all_in, all_out = self.catalog.get_all_connectable_attrs(node_item.node_type)
                in_map = {p.name: p for p in all_in}
                out_map = {p.name: p for p in all_out}
                in_specs = [
                    p
                    for p in node_item.in_port_specs
                    if p.name != attr_name or p.name in connected_in
                ]
                out_specs = [
                    p
                    for p in node_item.out_port_specs
                    if p.name != attr_name or p.name in connected_out
                ]
                # Ensure newly added extras are still kept
                for k in ex_in:
                    if k in in_map and all(s.name != k for s in in_specs):
                        in_specs.append(in_map[k])
                for k in ex_out:
                    if k in out_map and all(s.name != k for s in out_specs):
                        out_specs.append(out_map[k])

            node_item.in_port_specs = in_specs
            node_item.out_port_specs = out_specs
            if checked:
                node_item.pin_port(attr_name, direction)
                if node_item.display_mode == DISPLAY_COMPACT:
                    node_item.display_mode = DISPLAY_CONNECTED
            else:
                node_item.unpin_port(attr_name, direction)
            node_item.rebuild_ports()
            self._rebuild_wires(current_edges)

        parent_w = self.views()[0] if self.views() else None
        popup = PortPickerPopup(
            self.catalog,
            node_item.node_type,
            exposed_in=exposed_in,
            exposed_out=exposed_out,
            on_toggle_port=on_toggle,
            parent=parent_w,
        )
        popup.move(screen_pos)
        popup.show()

    def request_rename_node(self, node_item: NodeItem) -> None:
        new_name, ok = QtWidgets.QInputDialog.getText(
            None,
            "Rename Node",
            "New node name:",
            QtWidgets.QLineEdit.Normal,
            node_item.node_name,
        )
        if not ok or not new_name.strip() or new_name.strip() == node_item.node_name:
            return
        old_name = node_item.node_name
        actual = maya_bridge.rename_node(old_name, new_name.strip())
        if actual != old_name:
            self.nodes.pop(old_name, None)
            node_item.set_node_name(actual)
            self.nodes[actual] = node_item
            if old_name in self._saved_positions:
                self._saved_positions[actual] = self._saved_positions.pop(old_name)
            for bd in self.backdrops:
                if old_name in bd.members:
                    bd.members = [actual if m == old_name else m for m in bd.members]
                if bd.owner_seed == old_name:
                    bd.owner_seed = actual
            for bd_data in self._saved_backdrops.values():
                members = bd_data.get("members") or []
                if old_name in members:
                    bd_data["members"] = [actual if m == old_name else m for m in members]
                if bd_data.get("owner_seed") == old_name:
                    bd_data["owner_seed"] = actual
            self._current_seeds = [actual if s == old_name else s for s in self._current_seeds]
            self.persist_layout_to_maya()
            self.node_selected.emit(actual)
            self.status_message.emit(f"Renamed {old_name} -> {actual}")
            self.graph_mutated.emit()

    def create_backdrop_from_selection(
        self,
        scene_pos: QtCore.QPointF | None = None,
        nodes: list[NodeItem] | None = None,
    ) -> BackdropItem:
        target_nodes = (
            list(nodes)
            if nodes is not None
            else [it for it in self.selectedItems() if isinstance(it, NodeItem)]
        )
        preset_idx = len(self.backdrops) % len(theme.BACKDROP_PRESETS)
        color_hex = theme.BACKDROP_PRESETS[preset_idx][1]
        owner_seed = (
            self._current_seeds[0]
            if self._current_seeds
            else (target_nodes[0].node_name if target_nodes else "")
        )
        members = [n.node_name for n in target_nodes]
        bd = BackdropItem(
            title=f"Group {len(self.backdrops) + 1}",
            color_hex=color_hex,
            members=members,
            owner_seed=owner_seed,
        )

        if target_nodes:
            bd.fit_to_nodes(target_nodes)
        else:
            if scene_pos is not None:
                bd.setPos(scene_pos.x() - 210.0, scene_pos.y() - 130.0)
            else:
                bd.setPos(-210.0, -130.0)

        self.addItem(bd)
        self.backdrops.append(bd)
        self.sync_backdrop_state(bd)
        self.clearSelection()
        bd.setSelected(True)
        if target_nodes:
            self.status_message.emit(
                f"Created Backdrop around {len(target_nodes)} node(s) — click header swatch to change color"
            )
        else:
            self.status_message.emit("Created Backdrop (double-click title to rename, click swatch for color)")
        return bd

    def delete_backdrop(self, bd: BackdropItem) -> None:
        self._deleted_backdrop_uids.add(bd.uid)
        self._saved_backdrops.pop(bd.uid, None)
        if bd in self.backdrops:
            self.backdrops.remove(bd)
        if bd.scene() is self:
            self.removeItem(bd)
        self.persist_layout_to_maya()
        self.status_message.emit(f"Removed Backdrop '{bd.title}' (nodes preserved)")

    def _layout_dag_subset(
        self,
        node_names: set[str],
        x_spacing: float,
        y_gap: float,
    ) -> dict[str, tuple[float, float]]:
        """Arrange a subset of nodes left-to-right as a clean port-aligned DAG normalized to (0, 0)."""
        if not node_names:
            return {}

        adj: dict[str, list[str]] = defaultdict(list)
        indeg: dict[str, int] = {n: 0 for n in node_names}
        seen_edges: set[tuple[str, str]] = set()
        for w in self.wires:
            s = w.src_port.node_item.node_name
            d = w.dst_port.node_item.node_name
            if s != d and s in node_names and d in node_names and (s, d) not in seen_edges:
                seen_edges.add((s, d))
                adj[s].append(d)
                indeg[d] += 1

        depth: dict[str, int] = {n: 0 for n in node_names}
        q = deque([n for n, deg in indeg.items() if deg == 0])
        topo_order: list[str] = []
        while q:
            u = q.popleft()
            topo_order.append(u)
            for v in adj[u]:
                depth[v] = max(depth[v], depth[u] + 1)
                indeg[v] -= 1
                if indeg[v] == 0:
                    q.append(v)

        # Pull roots right-to-left so nodes sit directly adjacent to their consumers
        for u in reversed(topo_order):
            if adj[u]:
                depth[u] = min(depth[v] for v in adj[u]) - 1

        sorted_depths = sorted(set(depth.values()))
        col_remap = {d_val: idx for idx, d_val in enumerate(sorted_depths)}
        col_of = {n: col_remap[depth[n]] for n in node_names}

        columns: dict[int, list[str]] = defaultdict(list)
        for n in node_names:
            columns[col_of[n]].append(n)

        out_wires: dict[str, list[WireItem]] = defaultdict(list)
        for w in self.wires:
            s = w.src_port.node_item.node_name
            d = w.dst_port.node_item.node_name
            if s in node_names and d in node_names and col_of[s] < col_of[d]:
                out_wires[s].append(w)

        col_y: dict[str, float] = {}
        col_x: dict[str, float] = {}
        max_col = max(columns.keys())
        for c in range(max_col, -1, -1):
            names_in_col = columns.get(c, [])
            if not names_in_col:
                continue

            def _sort_key(n: str) -> tuple[float, float, str]:
                ws = [w for w in out_wires.get(n, ()) if w.dst_port.node_item.node_name in col_y]
                if ws:
                    avg_y = sum(
                        col_y[w.dst_port.node_item.node_name] + w.dst_port.y_offset for w in ws
                    ) / len(ws)
                    return (avg_y, self.nodes[n].pos().y(), n.lower())
                return (self.nodes[n].pos().y(), 0.0, n.lower())

            names_in_col.sort(key=_sort_key)
            total_h = (
                sum(self.nodes[n].total_height() for n in names_in_col)
                + y_gap * max(0, len(names_in_col) - 1)
            )
            y = -total_h / 2.0
            x = c * x_spacing
            for n in names_in_col:
                col_x[n] = x
                col_y[n] = y
                y += self.nodes[n].total_height() + y_gap

        min_x = min(col_x.values())
        min_y = min(col_y.values())
        return {n: (col_x[n] - min_x, col_y[n] - min_y) for n in node_names}

    def auto_layout(self, only_nodes: list[str] | None = None) -> None:
        """Backdrop-aware, branch- & component-separated left-to-right layered DAG layout."""
        target_names = set(only_nodes) if only_nodes else set(self.nodes.keys())
        if not target_names:
            return
        self._push_layout_undo()

        if only_nodes is not None:
            rel = self._layout_dag_subset(target_names, x_spacing=NODE_WIDTH + 150.0, y_gap=56.0)
            bottoms = [
                it.pos().y() + it.total_height()
                for n, it in self.nodes.items()
                if n not in target_names
            ]
            bottoms.extend(bd.pos().y() + bd._height for bd in self.backdrops)
            y_floor = (max(bottoms) + 130.0) if bottoms else 0.0
            for n, (lx, ly) in rel.items():
                it = self.nodes.get(n)
                if it is not None:
                    it.setPos(lx, y_floor + ly)
                    self._saved_positions[n] = (lx, y_floor + ly)
            self._assign_wire_lanes()
            self.persist_layout_to_maya()
            self.status_message.emit("Auto-arranged new nodes")
            return

        # 1) Determine disjoint Backdrop ownership (smallest backdrops claim first)
        all_stored_set = {
            m
            for bd in self.backdrops
            for m in bd.members
            if m in self.nodes
        }
        sorted_bds = sorted(self.backdrops, key=lambda b: (b._width * b._height, b.uid))
        claimed: set[str] = set()
        active_bd_blocks: list[tuple[BackdropItem, list[str]]] = []
        nested_bds: list[tuple[BackdropItem, list[str]]] = []
        empty_bds: list[BackdropItem] = []

        for bd in sorted_bds:
            stored = [m for m in bd.members if m in self.nodes]
            live = [n.node_name for n in bd.contained_nodes() if n.node_name in self.nodes]
            if stored:
                candidates = list(stored) + [
                    m for m in live if m not in stored and m not in all_stored_set
                ]
            else:
                candidates = [m for m in live if m not in all_stored_set]

            dedup_candidates: list[str] = []
            seen_c: set[str] = set()
            for m in candidates:
                if m not in seen_c:
                    seen_c.add(m)
                    dedup_candidates.append(m)

            owned = [m for m in dedup_candidates if m not in claimed]
            if owned:
                claimed.update(owned)
                active_bd_blocks.append((bd, owned))
            elif dedup_candidates:
                nested_bds.append((bd, dedup_candidates))
            else:
                empty_bds.append(bd)

        # 2) Build Super-Node Blocks (each active Backdrop becomes one rigid block; ungrouped nodes are 1-node blocks)
        blocks: list[dict[str, Any]] = []
        node_to_block: dict[str, int] = {}

        for bd, owned in active_bd_blocks:
            rel_inner = self._layout_dag_subset(set(owned), x_spacing=NODE_WIDTH + 120.0, y_gap=42.0)
            inner_w = max(lx + NODE_WIDTH for lx, _ in rel_inner.values())
            inner_h = max(ly + self.nodes[n].total_height() for n, (_, ly) in rel_inner.items())
            rel = {n: (28.0 + lx, 46.0 + ly) for n, (lx, ly) in rel_inner.items()}
            w = max(180.0, inner_w + 56.0)
            h = max(120.0, inner_h + 72.0)
            b_idx = len(blocks)
            blocks.append(
                {
                    "id": b_idx,
                    "bd": bd,
                    "members": owned,
                    "rel": rel,
                    "w": w,
                    "h": h,
                    "orig_y": bd.pos().y(),
                    "label": bd.title.lower(),
                    "branch_id": -1,
                }
            )
            for n in owned:
                node_to_block[n] = b_idx

        for n in sorted(self.nodes.keys(), key=lambda s: s.lower()):
            if n in claimed:
                continue
            item = self.nodes[n]
            b_idx = len(blocks)
            blocks.append(
                {
                    "id": b_idx,
                    "bd": None,
                    "members": [n],
                    "rel": {n: (0.0, 0.0)},
                    "w": float(NODE_WIDTH),
                    "h": float(item.total_height()),
                    "orig_y": item.pos().y(),
                    "label": n.lower(),
                    "branch_id": -1,
                }
            )
            node_to_block[n] = b_idx

        # 3) Split Blocks into connected components and lay out each component cleanly with layer/branch separation
        n_blocks = len(blocks)
        b_adj: dict[int, list[int]] = defaultdict(list)
        b_rev: dict[int, list[int]] = defaultdict(list)
        b_undirected: dict[int, set[int]] = defaultdict(set)
        seen_b_edges: set[tuple[int, int]] = set()
        b_wires_between: dict[tuple[int, int], list[WireItem]] = defaultdict(list)

        for w in self.wires:
            sb = node_to_block.get(w.src_port.node_item.node_name)
            db = node_to_block.get(w.dst_port.node_item.node_name)
            if sb is not None and db is not None and sb != db:
                b_wires_between[(sb, db)].append(w)
                if (sb, db) not in seen_b_edges:
                    seen_b_edges.add((sb, db))
                    b_adj[sb].append(db)
                    b_rev[db].append(sb)
                    b_undirected[sb].add(db)
                    b_undirected[db].add(sb)

        comp_visited: set[int] = set()
        components: list[list[int]] = []
        for start_bi in range(n_blocks):
            if start_bi in comp_visited:
                continue
            comp: list[int] = []
            cq = deque([start_bi])
            comp_visited.add(start_bi)
            while cq:
                u = cq.popleft()
                comp.append(u)
                for nb in b_undirected[u]:
                    if nb not in comp_visited:
                        comp_visited.add(nb)
                        cq.append(nb)
            components.append(comp)

        components.sort(
            key=lambda c: (
                min(blocks[i]["orig_y"] for i in c),
                -len(c),
                min(blocks[i]["label"] for i in c),
            )
        )

        def _is_layer_mixer_block(bi: int) -> bool:
            for m in blocks[bi]["members"]:
                item = self.nodes.get(m)
                if item is None:
                    continue
                nt = item.node_type
                if any(k in nt for k in ("Blend", "Mix", "Layer", "Switch")) or nt == "shadingEngine":
                    return True
            return False

        comp_layouts: list[dict[str, Any]] = []
        for comp in components:
            comp_set = set(comp)
            c_indeg = {i: sum(1 for u in b_rev[i] if u in comp_set) for i in comp}
            c_depth = {i: 0 for i in comp}
            bq = deque([i for i in comp if c_indeg[i] == 0])
            c_topo: list[int] = []
            while bq:
                u = bq.popleft()
                c_topo.append(u)
                for v in b_adj[u]:
                    if v in comp_set:
                        c_depth[v] = max(c_depth[v], c_depth[u] + 1)
                        c_indeg[v] -= 1
                        if c_indeg[v] == 0:
                            bq.append(v)

            for u in reversed(c_topo):
                outs = [v for v in b_adj[u] if v in comp_set]
                if outs:
                    c_depth[u] = min(c_depth[v] for v in outs) - 1

            sorted_depths = sorted(set(c_depth.values()))
            col_remap = {d_val: idx for idx, d_val in enumerate(sorted_depths)}
            b_col_of = {i: col_remap[c_depth[i]] for i in comp}

            c_columns: dict[int, list[int]] = defaultdict(list)
            for i in comp:
                c_columns[b_col_of[i]].append(i)

            # Detect layered/multi-branch material trees feeding a blender/mixer or multi-input hub
            mixer_candidates = [
                i for i in comp if len([u for u in b_rev[i] if u in comp_set]) >= 2 and _is_layer_mixer_block(i)
            ]
            if not mixer_candidates and len(comp) >= 6:
                multi_in = [i for i in comp if len([u for u in b_rev[i] if u in comp_set]) >= 2]
                if multi_in:
                    mixer_candidates = [max(multi_in, key=lambda i: (b_col_of[i], len(b_rev[i])))]

            branch_y_gap = 130.0 if mixer_candidates else 56.0
            if mixer_candidates:
                hub = max(mixer_candidates, key=lambda i: (b_col_of[i], len(b_rev[i])))
                in_edges_sorted: list[tuple[float, str, int]] = []
                for sb in b_rev[hub]:
                    if sb not in comp_set:
                        continue
                    ws = b_wires_between.get((sb, hub), [])
                    min_py = min((w.dst_port.y_offset for w in ws), default=0.0)
                    in_edges_sorted.append((min_py, blocks[sb]["label"], sb))
                in_edges_sorted.sort()

                assigned_branch: dict[int, int] = {}
                for b_branch_idx, (_, _, seed_sb) in enumerate(in_edges_sorted):
                    rq = deque([seed_sb])
                    if seed_sb not in assigned_branch:
                        assigned_branch[seed_sb] = b_branch_idx
                    while rq:
                        curr_b = rq.popleft()
                        for up_b in b_rev[curr_b]:
                            if up_b in comp_set and up_b != hub and up_b not in assigned_branch:
                                assigned_branch[up_b] = b_branch_idx
                                rq.append(up_b)
                for i in comp:
                    blocks[i]["branch_id"] = assigned_branch.get(i, -1)

            c_out_wires: dict[int, list[WireItem]] = defaultdict(list)
            for w in self.wires:
                sb = node_to_block.get(w.src_port.node_item.node_name)
                db = node_to_block.get(w.dst_port.node_item.node_name)
                if sb in comp_set and db in comp_set and b_col_of[sb] < b_col_of[db]:
                    c_out_wires[sb].append(w)

            # Adaptive horizontal column gutters based on wire congestion between columns
            max_c = max(c_columns.keys())
            col_w = {c: max(blocks[i]["w"] for i in c_columns[c]) for c in c_columns}
            col_x_start: dict[int, float] = {0: 0.0}
            for c in range(max_c):
                cross_count = sum(
                    len(ws)
                    for (sb, db), ws in b_wires_between.items()
                    if sb in comp_set and db in comp_set and b_col_of[sb] <= c < b_col_of[db]
                )
                gap_x = min(260.0, max(150.0, 96.0 + cross_count * 9.0))
                col_x_start[c + 1] = col_x_start[c] + col_w[c] + gap_x

            macro_y_gap = 56.0
            c_block_pos: dict[int, tuple[float, float]] = {}
            for c in range(max_c, -1, -1):
                idxs = c_columns.get(c, [])
                if not idxs:
                    continue

                def _b_sort_key(bi: int) -> tuple[int, float, float, str]:
                    br = blocks[bi]["branch_id"]
                    br_rank = br if br >= 0 else 9999
                    ws = [
                        w
                        for w in c_out_wires.get(bi, ())
                        if node_to_block.get(w.dst_port.node_item.node_name) in c_block_pos
                    ]
                    if ws:
                        ys = []
                        for w in ws:
                            dname = w.dst_port.node_item.node_name
                            dbi = node_to_block[dname]
                            d_by = c_block_pos[dbi][1]
                            d_ly = blocks[dbi]["rel"][dname][1]
                            ys.append(d_by + d_ly + w.dst_port.y_offset)
                        return (br_rank, sum(ys) / len(ys), blocks[bi]["orig_y"], blocks[bi]["label"])
                    return (br_rank, blocks[bi]["orig_y"], 0.0, blocks[bi]["label"])

                idxs.sort(key=_b_sort_key)

                # Compute total height including branch gaps
                col_h = 0.0
                for k_idx, bi in enumerate(idxs):
                    if k_idx > 0:
                        prev_br = blocks[idxs[k_idx - 1]]["branch_id"]
                        cur_br = blocks[bi]["branch_id"]
                        gap = branch_y_gap if (prev_br != cur_br and (prev_br >= 0 or cur_br >= 0)) else macro_y_gap
                        col_h += gap
                    col_h += blocks[bi]["h"]

                by = -col_h / 2.0
                for k_idx, bi in enumerate(idxs):
                    if k_idx > 0:
                        prev_br = blocks[idxs[k_idx - 1]]["branch_id"]
                        cur_br = blocks[bi]["branch_id"]
                        by += branch_y_gap if (prev_br != cur_br and (prev_br >= 0 or cur_br >= 0)) else macro_y_gap
                    bx = col_x_start[c] + (col_w[c] - blocks[bi]["w"])
                    c_block_pos[bi] = (bx, by)
                    by += blocks[bi]["h"]

            c_min_x = min(x for x, _ in c_block_pos.values())
            c_min_y = min(y for _, y in c_block_pos.values())
            c_max_x = max(x + blocks[bi]["w"] for bi, (x, _) in c_block_pos.items())
            c_max_y = max(y + blocks[bi]["h"] for bi, (_, y) in c_block_pos.items())
            norm_pos = {bi: (x - c_min_x, y - c_min_y) for bi, (x, y) in c_block_pos.items()}
            comp_layouts.append(
                {
                    "pos": norm_pos,
                    "w": c_max_x - c_min_x,
                    "h": c_max_y - c_min_y,
                }
            )

        # Stack independent connected components vertically with generous separation, right-aligned
        component_y_gap = 150.0
        max_comp_w = max((cl["w"] for cl in comp_layouts), default=0.0)
        total_stack_h = (
            sum(cl["h"] for cl in comp_layouts) + component_y_gap * max(0, len(comp_layouts) - 1)
        )
        block_pos: dict[int, tuple[float, float]] = {}
        cur_y = -total_stack_h / 2.0
        for cl in comp_layouts:
            x_shift = max_comp_w - cl["w"]
            for bi, (lx, ly) in cl["pos"].items():
                block_pos[bi] = (x_shift + lx, cur_y + ly)
            cur_y += cl["h"] + component_y_gap

        # 4) Apply final node positions & tightly re-fit Backdrops
        for bi, b in enumerate(blocks):
            bx, by = block_pos[bi]
            for n, (lx, ly) in b["rel"].items():
                it = self.nodes.get(n)
                if it is not None:
                    px, py = bx + lx, by + ly
                    it.setPos(px, py)
                    self._saved_positions[n] = (px, py)
            bd = b["bd"]
            if bd is not None:
                bd.fit_to_nodes([self.nodes[m] for m in b["members"]], notify=False)

        for bd, orig_members in nested_bds:
            bd.fit_to_nodes(
                [self.nodes[m] for m in orig_members],
                padding=(44.0, 66.0, 44.0, 38.0),
                notify=False,
            )

        if empty_bds:
            all_bottoms = [it.pos().y() + it.total_height() for it in self.nodes.values()]
            all_bottoms.extend(
                b["bd"].pos().y() + b["bd"]._height for b in blocks if b["bd"] is not None
            )
            all_bottoms.extend(bd.pos().y() + bd._height for bd, _ in nested_bds)
            ey = (max(all_bottoms) + 54.0) if all_bottoms else 0.0
            ex = 0.0
            for bd in empty_bds:
                bd.setPos(ex, ey)
                ex += bd._width + 36.0

        self._assign_wire_lanes()
        self.persist_layout_to_maya()
        self.status_message.emit("Auto-arranged graph")


class _GraphSearchBar(QtWidgets.QFrame):
    """Floating top-right overlay bar for searching and jumping to nodes/backdrops in GraphView."""

    query_changed = QtCore.Signal(str)
    next_requested = QtCore.Signal()
    prev_requested = QtCore.Signal()
    close_requested = QtCore.Signal()

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setFixedSize(320, 34)
        self.setStyleSheet(
            "QFrame { background-color: #3A3A3A; border: 1px solid #66A8DC; border-radius: 5px; }"
            "QLineEdit { background-color: #2E2E2E; color: #F2F2F2; border: 1px solid #525252; "
            "border-radius: 3px; padding: 2px 6px; font-size: 11.5px; }"
            "QLineEdit:focus { border-color: #66A8DC; }"
            "QToolButton { background-color: #4A4A4A; color: #EAEAEA; border: 1px solid #5E5E5E; "
            "border-radius: 3px; padding: 0px; font-size: 10px; font-weight: 700; }"
            "QToolButton:hover { background-color: #5C5C5C; }"
            "QLabel { background: transparent; border: none; color: #CCCCCC; font-size: 10.5px; }"
        )

        row = QtWidgets.QHBoxLayout(self)
        row.setContentsMargins(6, 4, 6, 4)
        row.setSpacing(4)

        self.search_edit = QtWidgets.QLineEdit()
        self.search_edit.setPlaceholderText("Find node in graph...")
        self.search_edit.setClearButtonEnabled(True)
        self.search_edit.setFixedHeight(24)
        self.search_edit.textChanged.connect(self.query_changed.emit)
        self.search_edit.installEventFilter(self)
        row.addWidget(self.search_edit, 1)

        self._count_lbl = QtWidgets.QLabel("0/0")
        self._count_lbl.setMinimumWidth(36)
        self._count_lbl.setAlignment(QtCore.Qt.AlignCenter)
        row.addWidget(self._count_lbl)

        btn_prev = QtWidgets.QToolButton()
        btn_prev.setText("▲")
        btn_prev.setFixedSize(22, 22)
        btn_prev.setToolTip("Previous Match (Shift+Enter)")
        btn_prev.clicked.connect(self.prev_requested.emit)
        row.addWidget(btn_prev)

        btn_next = QtWidgets.QToolButton()
        btn_next.setText("▼")
        btn_next.setFixedSize(22, 22)
        btn_next.setToolTip("Next Match (Enter)")
        btn_next.clicked.connect(self.next_requested.emit)
        row.addWidget(btn_next)

        btn_close = QtWidgets.QToolButton()
        btn_close.setText("×")
        btn_close.setFixedSize(22, 22)
        btn_close.setToolTip("Close (Esc)")
        btn_close.clicked.connect(self.close_requested.emit)
        row.addWidget(btn_close)

    def set_match_status(self, current: int, total: int, has_query: bool) -> None:
        if total > 0:
            self._count_lbl.setText(f"{current + 1}/{total}")
            self._count_lbl.setStyleSheet("background: transparent; border: none; color: #CCCCCC; font-size: 10.5px;")
        elif has_query:
            self._count_lbl.setText("0/0")
            self._count_lbl.setStyleSheet("background: transparent; border: none; color: #E86872; font-size: 10.5px; font-weight: 700;")
        else:
            self._count_lbl.setText("0/0")
            self._count_lbl.setStyleSheet("background: transparent; border: none; color: #9A9A9A; font-size: 10.5px;")

    def eventFilter(self, obj: QtCore.QObject, event: QtCore.QEvent) -> bool:
        if obj is self.search_edit and event.type() == QtCore.QEvent.KeyPress:
            key = event.key()  # type: ignore[attr-defined]
            mods = event.modifiers()  # type: ignore[attr-defined]
            if key in (QtCore.Qt.Key_Return, QtCore.Qt.Key_Enter):
                if mods & QtCore.Qt.ShiftModifier:
                    self.prev_requested.emit()
                else:
                    self.next_requested.emit()
                return True
            if key == QtCore.Qt.Key_Escape:
                self.close_requested.emit()
                return True
        return super().eventFilter(obj, event)


class GraphView(QtWidgets.QGraphicsView):
    """Smooth 60fps shader graph viewport with Tab Search, panning, zooming, and wire cutting."""

    def __init__(self, scene: GraphScene, parent=None) -> None:
        super().__init__(scene, parent)
        self._scene = scene
        self._zoom = 1.0
        self._panning = False
        self._zooming = False
        self._zoom_anchor_view = QtCore.QPoint()
        self._cutting = False
        self._last_mouse_pos = QtCore.QPoint()
        self._cut_start = QtCore.QPointF()
        self._cut_line: CutLineItem | None = None
        self._active_search_popup: TabSearchPopup | None = None
        self._rubber_banding = False
        self._lmb_item_deferred = False
        self._suppress_next_release = False
        self._suppress_context_menu = False
        self._mmb_drag_node: NodeItem | None = None
        self._mmb_press_pos = QtCore.QPoint()
        self._find_matches: list[Any] = []
        self._find_index: int = -1

        if QtGui.QPixmapCache.cacheLimit() < 131072:
            QtGui.QPixmapCache.setCacheLimit(131072)  # 128 MB for cached node cards

        # Pre-built 240x240 tiled dot-grid brush (10x fewer tile wraps on 2K viewports)
        tile = QtGui.QPixmap(240, 240)
        tile.fill(QtGui.QColor(theme.CANVAS_BG))
        tp = QtGui.QPainter(tile)
        tp.setPen(QtGui.QPen(QtGui.QColor(theme.CANVAS_GRID_DOT), 1.5))
        for gx in range(12, 240, 24):
            for gy in range(12, 240, 24):
                tp.drawPoint(gx, gy)
        tp.end()
        self._grid_brush = QtGui.QBrush(tile)
        self._solid_bg_brush = QtGui.QBrush(QtGui.QColor(theme.CANVAS_BG))

        self.setRenderHints(
            QtGui.QPainter.Antialiasing
            | QtGui.QPainter.TextAntialiasing
            | QtGui.QPainter.SmoothPixmapTransform
        )
        self.setOptimizationFlags(
            QtWidgets.QGraphicsView.DontSavePainterState
            | QtWidgets.QGraphicsView.DontAdjustForAntialiasing
        )
        self.setViewportUpdateMode(QtWidgets.QGraphicsView.SmartViewportUpdate)
        self.setTransformationAnchor(QtWidgets.QGraphicsView.NoAnchor)
        self.setResizeAnchor(QtWidgets.QGraphicsView.AnchorViewCenter)
        self.setDragMode(QtWidgets.QGraphicsView.RubberBandDrag)
        self.setHorizontalScrollBarPolicy(QtCore.Qt.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(QtCore.Qt.ScrollBarAlwaysOff)
        self.setFocusPolicy(QtCore.Qt.StrongFocus)
        self.setAcceptDrops(True)
        self.setMouseTracking(True)
        self.viewport().setMouseTracking(True)
        self.rubberBandChanged.connect(self._on_rubber_band_changed)

        self._find_bar = _GraphSearchBar(self.viewport())
        self._find_bar.hide()
        self._find_bar.query_changed.connect(self._update_find_matches)
        self._find_bar.next_requested.connect(self.find_next)
        self._find_bar.prev_requested.connect(self.find_prev)
        self._find_bar.close_requested.connect(self.close_find_bar)

        self._align_toolbar = AlignmentToolbar(self.viewport())
        self._align_toolbar.action_requested.connect(self._on_layout_action_requested)
        self._scene.selectionChanged.connect(self._update_align_toolbar)
        self._pending_node_drag: dict[str, Any] | None = None
        self._snap_guides: list[dict[str, Any]] = []
        self._toolbar_scene_bbox: tuple[float, float, float, float] | None = None

    # ------------------------------------------------------------------
    # Alignment toolbar + smart snapping helpers
    # ------------------------------------------------------------------

    def _on_layout_action_requested(self, action: str) -> None:
        self._scene.run_layout_action(action)
        self._update_align_toolbar()

    def _update_align_toolbar(self) -> None:
        tb = getattr(self, "_align_toolbar", None)
        if tb is None or not shiboken.isValid(self) or not shiboken.isValid(tb):
            return
        if not shiboken.isValid(self._scene):
            return
        if self._pending_node_drag is not None:
            tb.hide()
            return
        items = self._scene._selected_node_items()
        if len(items) < 2:
            self._toolbar_scene_bbox = None
            tb.hide()
            return
        boxes = [self._scene._node_box(it) for it in items]
        x0 = min(b.x for b in boxes)
        y0 = min(b.y for b in boxes)
        x1 = max(b.x + b.w for b in boxes)
        y1 = max(b.y + b.h for b in boxes)
        if self._toolbar_scene_bbox == (x0, y0, x1, y1) and tb.isVisible():
            transform_key = (
                self.horizontalScrollBar().value(),
                self.verticalScrollBar().value(),
                round(float(self.transform().m11()), 4),
                self.viewport().width(),
                self.viewport().height(),
            )
            if getattr(self, "_toolbar_view_key", None) == transform_key:
                return
            self._toolbar_view_key = transform_key
        else:
            self._toolbar_scene_bbox = (x0, y0, x1, y1)
            self._toolbar_view_key = (
                self.horizontalScrollBar().value(),
                self.verticalScrollBar().value(),
                round(float(self.transform().m11()), 4),
                self.viewport().width(),
                self.viewport().height(),
            )
        tb.set_states(self._scene.layout_action_states())
        tb.adjustSize()
        top_mid = self.mapFromScene(QtCore.QPointF((x0 + x1) / 2.0, y0))
        vw, vh = self.viewport().width(), self.viewport().height()
        tx = max(4, min(vw - tb.width() - 4, int(top_mid.x() - tb.width() / 2)))
        ty = top_mid.y() - tb.height() - 12
        if ty < 4:
            # Not enough room above: dock just below the selection's top edge inside the view.
            ty = max(4, min(vh - tb.height() - 4, top_mid.y() + 8))
        tb.move(tx, ty)
        tb.show()
        tb.raise_()

    def _node_press_hits_controls(self, node: NodeItem, view_pos: QtCore.QPoint) -> bool:
        local = node.mapFromScene(self.mapToScene(view_pos))
        try:
            if node._other_port_at_local_pos(local) is not None:
                return True
            if node._collapse_btn_rect().contains(local):
                return True
            if node._add_port_btn_rect().contains(local):
                return True
            if node._expand_port_at_local_pos(local) is not None:
                return True
            port = node._port_at_local_pos(local)
            if port is not None:
                return True
        except Exception:
            return False
        return False

    def _begin_drag_snap_session(self) -> None:
        pending = self._pending_node_drag
        if pending is None:
            return
        items = self._scene._selected_node_items()
        if pending["node"] not in items:
            items = [pending["node"]]
        if not items:
            self._pending_node_drag = None
            return
        items_info: dict[str, dict[str, Any]] = {}
        boxes: list[layout_tools.Box] = []
        for it in items:
            p = it.pos()
            h = float(it.total_height())
            items_info[it.node_name] = {"item": it, "start": (p.x(), p.y()), "h": h}
            boxes.append(layout_tools.Box(it.node_name, p.x(), p.y(), float(NODE_WIDTH), h))
        targets = [
            self._scene._node_box(it)
            for name, it in self._scene.nodes.items()
            if name not in items_info
        ]
        wires: list[tuple[float, float]] = []
        for w in self._scene.wires:
            a = w.src_port.node_item
            b = w.dst_port.node_item
            if a.node_name in items_info and b.node_name not in items_info:
                wires.append((w.src_port.socket_scene_pos().y(), w.dst_port.socket_scene_pos().y()))
            elif b.node_name in items_info and a.node_name not in items_info:
                wires.append((w.dst_port.socket_scene_pos().y(), w.src_port.socket_scene_pos().y()))
        pending["items"] = items_info
        pending["boxes"] = boxes
        pending["targets"] = targets
        pending["wires"] = wires
        pending["keys"] = {"x": None, "y": None}
        pending["active"] = True
        self._scene._drag_snap_items = set(items_info.keys())
        self._scene._drag_snap_offset = (0.0, 0.0)
        self._align_toolbar.hide()

    def _update_drag_snap(self, event: QtGui.QMouseEvent, pos: QtCore.QPoint) -> None:
        pending = self._pending_node_drag
        if pending is None or not pending.get("active"):
            return
        if not (event.buttons() & QtCore.Qt.LeftButton):
            self._finish_node_drag_snap()
            return
        if event.modifiers() & QtCore.Qt.ShiftModifier:
            self._scene._drag_snap_offset = (0.0, 0.0)
            self._snap_guides = []
            pending["keys"] = {"x": None, "y": None}
            return
        hist = self._scene.history
        if not hist.get_ui_pref("smart_guides", True):
            self._scene._drag_snap_offset = (0.0, 0.0)
            self._snap_guides = []
            return
        cur_scene = self.mapToScene(pos)
        delta = cur_scene - pending["press_scene"]
        dx, dy = float(delta.x()), float(delta.y())
        raw_boxes = [
            layout_tools.Box(name, info["start"][0] + dx, info["start"][1] + dy, float(NODE_WIDTH), info["h"])
            for name, info in pending["items"].items()
        ]
        wire_pairs = [(my + dy, other) for (my, other) in pending["wires"]]
        scale = max(0.05, float(self.transform().m11()))
        in_px = float(hist.get_ui_pref("snap_distance", 8))
        out_px = in_px * (14.0 / 8.0)
        try:
            scope = float(hist.get_ui_pref("snap_scope", 0))
        except Exception:
            scope = 0.0
        res = layout_tools.solve_drag_snap(
            raw_boxes,
            pending["targets"],
            wire_pairs,
            scale=scale,
            in_px=in_px,
            out_px=out_px,
            current=pending.get("keys"),
            snap_edges=bool(hist.get_ui_pref("snap_edges", True)),
            snap_wires=bool(hist.get_ui_pref("snap_wires", True)),
            scope=scope,
        )
        pending["keys"] = {"x": res["key_x"], "y": res["key_y"]}
        self._scene._drag_snap_offset = (res["dx"], res["dy"])
        self._snap_guides = res["guides"]
        self.viewport().update()

    def _finish_node_drag_snap(self) -> None:
        pending = self._pending_node_drag
        self._pending_node_drag = None
        if shiboken.isValid(self._scene):
            self._scene._drag_snap_offset = None
            self._scene._drag_snap_items = None
        had_session = bool(pending and pending.get("active"))
        self._snap_guides = []
        self.viewport().update()
        if had_session:
            QtCore.QTimer.singleShot(0, self._update_align_toolbar)
        self._update_align_toolbar()

    def _build_layout_menu(self, menu: QtWidgets.QMenu, sel_nodes: list[NodeItem]) -> None:
        if len(sel_nodes) >= 2:
            states = self._scene.layout_action_states()
            align_menu = menu.addMenu("Align")
            for act, label in (
                ("left", "Align Left"),
                ("hcenter", "Align Horizontal Center"),
                ("right", "Align Right"),
                ("top", "Align Top"),
                ("vcenter", "Align Vertical Center"),
                ("bottom", "Align Bottom"),
            ):
                a = align_menu.addAction(label)
                a.setEnabled(states.get(act, ("na", None))[0] == "ok")
                a.triggered.connect(lambda _=False, act=act: self._on_layout_action_requested(act))
            dist_menu = menu.addMenu("Distribute")
            for act, label, tip in (
                ("distX", "Distribute Horizontally", "Requires 3+ vertical lanes"),
                ("distY", "Distribute Vertically", "Requires 3+ horizontal lanes"),
            ):
                a = dist_menu.addAction(label)
                a.setToolTip(tip)
                a.setEnabled(states.get(act, ("na", None))[0] == "ok")
                a.triggered.connect(lambda _=False, act=act: self._on_layout_action_requested(act))
        undo_act = menu.addAction("Undo Last Layout")
        undo_act.setEnabled(bool(self._scene._layout_undo_stack))
        undo_act.triggered.connect(self._scene.undo_last_layout)
        snap_menu = menu.addMenu("Smart Guides")
        hist = self._scene.history
        for key, label in (
            ("smart_guides", "Enable Smart Guides"),
            ("snap_wires", "Snap: Flatten Wires"),
            ("snap_edges", "Snap: Align Edges / Adjacency"),
        ):
            a = snap_menu.addAction(label)
            a.setCheckable(True)
            a.setChecked(bool(hist.get_ui_pref(key, True)))
            a.triggered.connect(lambda checked, k=key: hist.set_ui_pref(k, bool(checked)))

    def drawForeground(self, painter: QtGui.QPainter, rect: QtCore.QRectF) -> None:
        super().drawForeground(painter, rect)
        if self._snap_guides:
            painter.save()
            pen = QtGui.QPen(QtGui.QColor(theme.ACCENT_BLUE))
            pen.setWidthF(1.0)
            pen.setCosmetic(True)
            painter.setPen(pen)
            painter.setBrush(QtCore.Qt.NoBrush)
            for g in self._snap_guides:
                if g.get("orient") == "v":
                    x = float(g["pos"])
                    painter.drawLine(QtCore.QPointF(x, float(g["start"])), QtCore.QPointF(x, float(g["end"])))
                else:
                    y = float(g["pos"])
                    painter.drawLine(QtCore.QPointF(float(g["start"]), y), QtCore.QPointF(float(g["end"]), y))
            painter.restore()
        if self._pending_node_drag is None and self._scene._selected_node_items():
            self._update_align_toolbar()

    def set_drop_hover(self, active: bool) -> None:
        if active:
            self.setStyleSheet("QGraphicsView { border: 2px solid #66C2FF; }")
        else:
            self.setStyleSheet("")

    def handle_mmb_canvas_drop(
        self,
        src_node: str,
        global_pos: QtCore.QPoint,
        modifiers: Any = None,
    ) -> None:
        view_pos = self.viewport().mapFromGlobal(global_pos)
        scene_pos = self.mapToScene(view_pos)
        include_net = bool(modifiers & QtCore.Qt.ShiftModifier) if modifiers is not None else False
        item = self._scene.add_existing_node_at(src_node, scene_pos, include_network=include_net)
        if item is not None and include_net:
            self.frame_all()

    def _position_find_bar(self) -> None:
        vw = self.viewport().width()
        x = max(10, vw - self._find_bar.width() - 10)
        self._find_bar.move(x, 10)

    def resizeEvent(self, event: QtGui.QResizeEvent) -> None:
        super().resizeEvent(event)
        if self._find_bar.isVisible():
            self._position_find_bar()

    def open_find_bar(self) -> None:
        self._position_find_bar()
        self._find_bar.show()
        self._find_bar.raise_()
        self._find_bar.search_edit.setFocus()
        self._find_bar.search_edit.selectAll()
        if self._find_bar.search_edit.text().strip():
            self._update_find_matches(self._find_bar.search_edit.text())

    def close_find_bar(self) -> None:
        self._find_bar.hide()
        self.setFocus()

    def _update_find_matches(self, query: str) -> None:
        q = query.strip().lower()
        self._find_matches = []
        self._find_index = -1
        if not q:
            self._find_bar.set_match_status(0, 0, False)
            return

        ranked: list[tuple[int, str, Any]] = []
        for item in self._scene.nodes.values():
            name_l = item.node_name.lower()
            type_l = item.node_type.lower()
            entry = self._scene.catalog.get_entry(item.node_type)
            lbl_l = entry.label.lower() if entry else ""
            if name_l == q:
                ranked.append((0, name_l, item))
            elif name_l.startswith(q):
                ranked.append((1, name_l, item))
            elif q in name_l:
                ranked.append((2, name_l, item))
            elif q in type_l or q in lbl_l:
                ranked.append((3, name_l, item))

        for bd in self._scene.backdrops:
            title_l = bd.title.lower()
            if q in title_l:
                ranked.append((4, title_l, bd))

        ranked.sort(key=lambda t: (t[0], t[1]))
        self._find_matches = [it for _, _, it in ranked]
        if self._find_matches:
            self._focus_find_match(0)
        else:
            self._find_bar.set_match_status(0, 0, True)

    def _focus_find_match(self, index: int) -> None:
        # Prune items that may have been removed from the scene since the last query
        self._find_matches = [it for it in self._find_matches if it.scene() is self._scene]
        if not self._find_matches:
            self._find_index = -1
            self._find_bar.set_match_status(0, 0, bool(self._find_bar.search_edit.text().strip()))
            return
        self._find_index = index % len(self._find_matches)
        target = self._find_matches[self._find_index]
        self._scene.clearSelection()
        target.setSelected(True)
        if self._zoom < 0.65:
            self.resetTransform()
            self.scale(0.85, 0.85)
            self._zoom = 0.85
        self.centerOn(target)
        self._find_bar.set_match_status(self._find_index, len(self._find_matches), True)

    def find_next(self) -> None:
        if not self._find_matches:
            self._update_find_matches(self._find_bar.search_edit.text())
            return
        self._focus_find_match(self._find_index + 1)

    def find_prev(self) -> None:
        if not self._find_matches:
            self._update_find_matches(self._find_bar.search_edit.text())
            return
        self._focus_find_match(self._find_index - 1)

    def _on_rubber_band_changed(self, rect: QtCore.QRect, _from: QtCore.QPointF, _to: QtCore.QPointF) -> None:
        if not shiboken.isValid(self):
            return
        active = not rect.isNull()
        self._rubber_banding = active
        self._scene.set_selection_deferred(active)

    def drawBackground(self, painter: QtGui.QPainter, rect: QtCore.QRectF) -> None:
        painter.fillRect(rect, self._grid_brush if self._zoom > 0.45 else self._solid_bg_brush)

    def event(self, ev: QtCore.QEvent) -> bool:
        # Intercept Tab before Qt focus navigation consumes it!
        if ev.type() == QtCore.QEvent.KeyPress and ev.key() == QtCore.Qt.Key_Tab:
            cursor_global = QtGui.QCursor.pos()
            view_pos = self.viewport().mapFromGlobal(cursor_global)
            if not self.viewport().rect().contains(view_pos):
                view_pos = self.viewport().rect().center()
                cursor_global = self.viewport().mapToGlobal(view_pos)
            scene_pos = self.mapToScene(view_pos)
            connect_from = None
            if self._scene.is_wiring():
                connect_from = self._scene._drag_port
                self._scene.cancel_wire_drag(notify=False)
            self.open_tab_search(cursor_global, scene_pos, connect_from_port=connect_from)
            return True
        return super().event(ev)

    def close_search_popup(self) -> None:
        if self._active_search_popup is not None:
            try:
                self._active_search_popup.close()
            except Exception:
                pass
            self._active_search_popup = None

    def open_tab_search(
        self,
        global_pos: QtCore.QPoint,
        scene_pos: QtCore.QPointF,
        connect_from_port: PortItem | None = None,
    ) -> TabSearchPopup:
        self.close_search_popup()
        hint = ""
        if connect_from_port is not None:
            arrow = "->" if connect_from_port.direction == "out" else "<-"
            hint = f"Connect {connect_from_port.node_item.node_name}.{connect_from_port.name} {arrow}"

        popup = TabSearchPopup(
            self._scene.catalog,
            self._scene.history,
            context_hint=hint,
            parent=self,
        )
        popup.node_chosen.connect(
            lambda node_type: self._scene.add_node_at(node_type, scene_pos, auto_connect_from=connect_from_port)
        )
        popup.destroyed.connect(lambda *_: setattr(self, "_active_search_popup", None))
        self._active_search_popup = popup
        popup.move(global_pos)
        popup.show()
        popup.search_edit.setFocus()
        return popup

    def _frame_items(self, items: list[Any]) -> None:
        if not items:
            self.resetTransform()
            self._zoom = 1.0
            self.centerOn(0, 0)
            return

        rect = items[0].sceneBoundingRect()
        for it in items[1:]:
            rect = rect.united(it.sceneBoundingRect())
        rect.adjust(-90, -70, 90, 70)
        self.setTransformationAnchor(QtWidgets.QGraphicsView.AnchorViewCenter)
        self.fitInView(rect, QtCore.Qt.KeepAspectRatio)
        t = self.transform()
        self._zoom = t.m11()
        if self._zoom > 1.0:
            factor = 1.0 / self._zoom
            self.scale(factor, factor)
            self._zoom = 1.0
        self.centerOn(rect.center())
        self.setTransformationAnchor(QtWidgets.QGraphicsView.NoAnchor)

    def frame_all(self) -> None:
        items = list(self._scene.nodes.values()) + list(self._scene.backdrops)
        self._frame_items(items)

    def frame_all_or_selected(self) -> None:
        sel = [it for it in self._scene.selectedItems() if isinstance(it, (NodeItem, BackdropItem))]
        items = sel if sel else (list(self._scene.nodes.values()) + list(self._scene.backdrops))
        self._frame_items(items)

    def reset_zoom(self) -> None:
        sel = [it for it in self._scene.selectedItems() if isinstance(it, (NodeItem, BackdropItem))]
        items = sel if sel else list(self._scene.nodes.values())
        self.resetTransform()
        self._zoom = 1.0
        if items:
            rect = items[0].sceneBoundingRect()
            for it in items[1:]:
                rect = rect.united(it.sceneBoundingRect())
            self.centerOn(rect.center())
        else:
            self.centerOn(0, 0)

    def get_view_state(self) -> tuple[float, float, float]:
        """Return (zoom, center_x, center_y) in scene coordinates."""
        center = self.mapToScene(self.viewport().rect().center())
        return float(self._zoom), float(center.x()), float(center.y())

    def restore_view_state(self, zoom: float, cx: float, cy: float) -> None:
        """Restore exact zoom scale and centered scene position."""
        z = max(0.15, min(2.5, float(zoom)))
        self._zoom = z
        self.setTransform(QtGui.QTransform.fromScale(z, z))
        self.centerOn(float(cx), float(cy))

    def _select_connected(self, upstream: bool, downstream: bool) -> None:
        added, had_selection = self._scene.select_connected_nodes(upstream=upstream, downstream=downstream)
        if not had_selection:
            self._scene.status_message.emit("Select a node in the graph first")
            return
        if upstream and downstream:
            label = "upstream + downstream"
        elif upstream:
            label = "upstream"
        else:
            label = "downstream"
        if added:
            self._scene.status_message.emit(f"Selected {added} connected {label} node(s)")
        else:
            self._scene.status_message.emit(f"No additional connected {label} nodes")

    def keyPressEvent(self, event: QtGui.QKeyEvent) -> None:
        key = event.key()
        mods = event.modifiers()
        if key == QtCore.Qt.Key_Escape and NodeMmbDragSession.is_active():
            NodeMmbDragSession.cancel()
            self._mmb_drag_node = None
            event.accept()
            return
        if key == QtCore.Qt.Key_Escape and self._find_bar.isVisible():
            self.close_find_bar()
            event.accept()
            return
        if key == QtCore.Qt.Key_Escape and self._scene.is_wiring():
            self._scene.cancel_wire_drag(notify=True)
            event.accept()
            return
        if key == QtCore.Qt.Key_Z and (mods & QtCore.Qt.ControlModifier):
            if mods & QtCore.Qt.ShiftModifier:
                self._scene.redo_requested.emit()
            else:
                self._scene.undo_requested.emit()
            event.accept()
            return
        if key == QtCore.Qt.Key_Y and (mods & QtCore.Qt.ControlModifier):
            self._scene.redo_requested.emit()
            event.accept()
            return
        if key == QtCore.Qt.Key_F and (mods & QtCore.Qt.ControlModifier):
            self.open_find_bar()
            event.accept()
            return
        if key == QtCore.Qt.Key_D and (mods & QtCore.Qt.ControlModifier):
            self._scene.duplicate_selected()
            event.accept()
            return
        if key == QtCore.Qt.Key_C and (mods & QtCore.Qt.ControlModifier):
            self._scene.copy_selected()
            event.accept()
            return
        if key == QtCore.Qt.Key_V and (mods & QtCore.Qt.ControlModifier):
            cursor_global = QtGui.QCursor.pos()
            view_pos = self.viewport().mapFromGlobal(cursor_global)
            target_pos = self.mapToScene(view_pos) if self.viewport().rect().contains(view_pos) else None
            self._scene.paste_clipboard(target_pos)
            event.accept()
            return
        if key == QtCore.Qt.Key_S and not (mods & QtCore.Qt.ControlModifier):
            sel_nodes = [it for it in self._scene.selectedItems() if isinstance(it, NodeItem)]
            self._scene.solo_requested.emit(sel_nodes[0].node_name if sel_nodes else "")
            event.accept()
            return
        if key in (QtCore.Qt.Key_Comma, QtCore.Qt.Key_Period, QtCore.Qt.Key_Slash) and not (
            mods & (QtCore.Qt.ControlModifier | QtCore.Qt.AltModifier | QtCore.Qt.ShiftModifier)
        ):
            if key == QtCore.Qt.Key_Comma:
                self._select_connected(upstream=True, downstream=False)
            elif key == QtCore.Qt.Key_Period:
                self._select_connected(upstream=False, downstream=True)
            else:
                self._select_connected(upstream=True, downstream=True)
            event.accept()
            return
        if not (mods & (QtCore.Qt.ControlModifier | QtCore.Qt.AltModifier)):
            if key == QtCore.Qt.Key_1:
                self._scene.set_nodes_display_mode(DISPLAY_COMPACT)
                event.accept()
                return
            if key == QtCore.Qt.Key_2:
                self._scene.set_nodes_display_mode(DISPLAY_CONNECTED)
                event.accept()
                return
            if key == QtCore.Qt.Key_3:
                self._scene.set_nodes_display_mode(DISPLAY_FULL)
                event.accept()
                return
        if key == QtCore.Qt.Key_A:
            self.frame_all()
            event.accept()
            return
        if key == QtCore.Qt.Key_F:
            self.frame_all_or_selected()
            event.accept()
            return
        if key == QtCore.Qt.Key_L:
            self._scene.auto_layout()
            self.frame_all_or_selected()
            event.accept()
            return
        if key in (QtCore.Qt.Key_Delete, QtCore.Qt.Key_Backspace):
            self._scene.delete_selected()
            event.accept()
            return
        if key == QtCore.Qt.Key_B and (mods & QtCore.Qt.ShiftModifier):
            self._scene.create_backdrop_from_selection()
            event.accept()
            return
        super().keyPressEvent(event)

    @staticmethod
    def _extract_image_urls(mime: QtCore.QMimeData) -> list[str]:
        if not mime.hasUrls():
            return []
        paths: list[str] = []
        for url in mime.urls():
            if url.isLocalFile():
                p = url.toLocalFile()
                if os.path.splitext(p)[1].lower() in maya_bridge.IMAGE_EXTENSIONS and os.path.isfile(p):
                    paths.append(p)
        return paths

    def dragEnterEvent(self, event: QtGui.QDragEnterEvent) -> None:
        if self._extract_image_urls(event.mimeData()):
            event.acceptProposedAction()
            return
        super().dragEnterEvent(event)

    def dragMoveEvent(self, event: QtGui.QDragMoveEvent) -> None:
        if self._extract_image_urls(event.mimeData()):
            event.acceptProposedAction()
            return
        super().dragMoveEvent(event)

    def dropEvent(self, event: QtGui.QDropEvent) -> None:
        paths = self._extract_image_urls(event.mimeData())
        if paths:
            pos = event.position().toPoint() if hasattr(event, "position") else event.pos()
            scene_pos = QtCore.QPointF(self.mapToScene(pos))
            event.acceptProposedAction()
            QtCore.QTimer.singleShot(
                0,
                lambda ps=list(paths), sp=scene_pos, s=self._scene, v=self: (
                    s.import_dropped_images(ps, sp) if shiboken.isValid(v) else None
                ),
            )
            return
        super().dropEvent(event)

    def _zoom_at(self, anchor_view: QtCore.QPoint, factor: float) -> None:
        """Scale the view by *factor* while keeping the scene point under
        *anchor_view* (viewport pixel) pinned at that exact viewport pixel.
        Explicit scrollbar compensation is used instead of AnchorUnderMouse so
        the anchor never drifts when the cursor itself moves during a drag."""
        anchor_scene = self.mapToScene(anchor_view)
        self.scale(factor, factor)
        new_view = self.viewportTransform().map(anchor_scene)
        dx = int(round(new_view.x() - anchor_view.x()))
        dy = int(round(new_view.y() - anchor_view.y()))
        if dx:
            hb = self.horizontalScrollBar()
            hb.setValue(hb.value() + dx)
        if dy:
            vb = self.verticalScrollBar()
            vb.setValue(vb.value() + dy)

    def wheelEvent(self, event: QtGui.QWheelEvent) -> None:
        delta = event.angleDelta().y()
        if delta == 0:
            return
        factor = 1.15 if delta > 0 else 1.0 / 1.15
        new_zoom = self._zoom * factor
        if new_zoom < 0.15 or new_zoom > 2.5:
            return
        self._zoom = new_zoom
        self._zoom_at(event_pos(event), factor)

    def mousePressEvent(self, event: QtGui.QMouseEvent) -> None:
        self.close_search_popup()
        self._suppress_context_menu = False
        self._pending_node_drag = None
        pos = event_pos(event)
        mods = event.modifiers()

        # MMB on a NodeItem (without Alt) initiates Maya-style MMB Drag-and-Drop onto Inspector;
        # MMB on empty canvas/backdrop/wire or Alt+LMB/Alt+MMB pans the graph.
        if event.button() == QtCore.Qt.MiddleButton and not (mods & QtCore.Qt.AltModifier):
            item = self.itemAt(pos)
            if isinstance(item, NodeItem):
                self._mmb_drag_node = item
                self._mmb_press_pos = pos
                event.accept()
                return
            self._panning = True
            self._last_mouse_pos = pos
            self.setCursor(QtCore.Qt.ClosedHandCursor)
            event.accept()
            return

        if (event.button() == QtCore.Qt.MiddleButton or event.button() == QtCore.Qt.LeftButton) and (
            mods & QtCore.Qt.AltModifier
        ):
            self._panning = True
            self._last_mouse_pos = pos
            self.setCursor(QtCore.Qt.ClosedHandCursor)
            event.accept()
            return

        # Zoom: Alt + Right
        if event.button() == QtCore.Qt.RightButton and (mods & QtCore.Qt.AltModifier):
            self._zooming = True
            self._zoom_anchor_view = QtCore.QPoint(pos)
            self._last_mouse_pos = pos
            self._suppress_context_menu = True
            self.setCursor(QtCore.Qt.SizeVerCursor)
            event.accept()
            return

        # Knife cut: Ctrl + Right
        if event.button() == QtCore.Qt.RightButton and (mods & QtCore.Qt.ControlModifier):
            self._cutting = True
            self._suppress_context_menu = True
            self._cut_start = self.mapToScene(pos)
            self._cut_line = CutLineItem(self._cut_start)
            self._scene.addItem(self._cut_line)
            event.accept()
            return

        # Sticky wire mode: click target to connect or click empty space / RMB to cancel
        if self._scene.is_wiring() and self._scene._wire_sticky:
            if event.button() == QtCore.Qt.RightButton and not (mods & (QtCore.Qt.AltModifier | QtCore.Qt.ControlModifier)):
                self._scene.cancel_wire_drag(notify=True)
                self._suppress_context_menu = True
                event.accept()
                return
            if event.button() == QtCore.Qt.LeftButton and not (mods & QtCore.Qt.AltModifier):
                self._scene.handle_sticky_wire_click(self.mapToScene(pos), self)
                self._suppress_next_release = True
                event.accept()
                return

        # Preserve marquee selection when right-clicking canvas or selected items
        if event.button() == QtCore.Qt.RightButton and not (mods & (QtCore.Qt.AltModifier | QtCore.Qt.ControlModifier)):
            item = self.itemAt(pos)
            has_selected_nodes = any(isinstance(it, NodeItem) for it in self._scene.selectedItems())
            if item is None or item.isSelected() or (isinstance(item, BackdropItem) and has_selected_nodes):
                event.accept()
                return
            if isinstance(item, (NodeItem, BackdropItem)):
                self._scene.clearSelection()
                item.setSelected(True)
            event.accept()
            return

        # Defer heavy Inspector rebuilds during box marquee drag or node/backdrop drag
        if event.button() == QtCore.Qt.LeftButton and not (mods & QtCore.Qt.AltModifier):
            hit = self.itemAt(pos)
            if hit is None:
                self._rubber_banding = True
                self._scene.set_selection_deferred(True)
            elif isinstance(hit, (NodeItem, BackdropItem)):
                self._lmb_item_deferred = True
                self._scene.set_inspector_deferred(True)
                if isinstance(hit, NodeItem) and not self._node_press_hits_controls(hit, pos):
                    self._pending_node_drag = {
                        "node": hit,
                        "press_view": QtCore.QPoint(pos),
                        "press_scene": QtCore.QPointF(self.mapToScene(pos)),
                    }
                else:
                    self._pending_node_drag = None

        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QtGui.QMouseEvent) -> None:
        pos = event_pos(event)
        if NodeMmbDragSession.is_active():
            if not (event.buttons() & QtCore.Qt.MiddleButton):
                NodeMmbDragSession.finish(QtGui.QCursor.pos())
                self._mmb_drag_node = None
            else:
                NodeMmbDragSession.update(QtGui.QCursor.pos())
            event.accept()
            return

        if self._mmb_drag_node is not None:
            if not (event.buttons() & QtCore.Qt.MiddleButton):
                self._mmb_drag_node = None
                event.accept()
                return
            if (pos - self._mmb_press_pos).manhattanLength() >= QtWidgets.QApplication.startDragDistance():
                node_item = self._mmb_drag_node
                self._mmb_drag_node = None
                NodeMmbDragSession.begin(
                    node_item.node_name,
                    node_item.node_type,
                    theme.get_category_color(node_item.category),
                    QtGui.QCursor.pos(),
                    host_widget=self,
                )
            event.accept()
            return

        if self._panning:
            delta = pos - self._last_mouse_pos
            self._last_mouse_pos = pos
            self.horizontalScrollBar().setValue(self.horizontalScrollBar().value() - delta.x())
            self.verticalScrollBar().setValue(self.verticalScrollBar().value() - delta.y())
            event.accept()
            return

        if self._zooming:
            delta = pos.y() - self._last_mouse_pos.y()
            self._last_mouse_pos = pos
            factor = 1.0 - delta * 0.006
            new_zoom = self._zoom * factor
            if 0.15 <= new_zoom <= 2.5:
                self._zoom = new_zoom
                self._zoom_at(self._zoom_anchor_view, factor)
            event.accept()
            return

        if self._cutting and self._cut_line is not None:
            self._cut_line.set_end_pos(self.mapToScene(pos))
            event.accept()
            return

        if self._scene.is_wiring():
            self._scene.update_wire_drag(self.mapToScene(pos))
            event.accept()
            return

        if self._pending_node_drag is not None:
            pending = self._pending_node_drag
            if not (event.buttons() & QtCore.Qt.LeftButton):
                self._finish_node_drag_snap()
            else:
                if not pending.get("active"):
                    if (pos - pending["press_view"]).manhattanLength() >= QtWidgets.QApplication.startDragDistance():
                        self._begin_drag_snap_session()
                if pending.get("active"):
                    self._update_drag_snap(event, pos)
            super().mouseMoveEvent(event)
            if self._snap_guides:
                self.viewport().update()
            return

        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: QtGui.QMouseEvent) -> None:
        pos = event_pos(event)
        if NodeMmbDragSession.is_active():
            NodeMmbDragSession.finish(QtGui.QCursor.pos())
            self._mmb_drag_node = None
            event.accept()
            return

        if self._mmb_drag_node is not None:
            self._mmb_drag_node = None
            event.accept()
            return

        if self._panning:
            self._panning = False
            self.setCursor(QtCore.Qt.ArrowCursor)
            event.accept()
            return

        if self._zooming:
            self._zooming = False
            self._suppress_context_menu = True
            self.setCursor(QtCore.Qt.ArrowCursor)
            event.accept()
            return

        if self._cutting:
            self._cutting = False
            self._suppress_context_menu = True
            if self._cut_line is not None:
                self._scene.removeItem(self._cut_line)
                self._cut_line = None
            self._scene.cut_wires_along_line(self._cut_start, self.mapToScene(pos))
            event.accept()
            return

        if self._suppress_next_release:
            self._suppress_next_release = False
            self._release_lmb_inspector_defer()
            event.accept()
            return

        if self._scene.is_wiring():
            self._scene.handle_wire_release(self.mapToScene(pos), self)
            self._release_lmb_inspector_defer()
            event.accept()
            return

        if self._pending_node_drag is not None:
            pending_active = bool(self._pending_node_drag.get("active"))
            items_start = None
            if pending_active:
                items_start = {
                    name: info["start"] for name, info in self._pending_node_drag["items"].items()
                }
            self._finish_node_drag_snap()
            super().mouseReleaseEvent(event)
            if items_start is not None:
                self._commit_drag_layout(items_start)
            if self._rubber_banding:
                self._rubber_banding = False
                self._scene.set_selection_deferred(False)
            self._release_lmb_inspector_defer()
            return

        super().mouseReleaseEvent(event)
        if self._rubber_banding:
            self._rubber_banding = False
            self._scene.set_selection_deferred(False)
        self._release_lmb_inspector_defer()

    def _commit_drag_layout(self, items_start: dict[str, tuple[float, float]]) -> None:
        """After a node drag that actually changed positions, record undo + persist."""
        moved = False
        for name, (sx, sy) in items_start.items():
            it = self._scene.nodes.get(name)
            if it is not None and (abs(it.pos().x() - sx) > 0.01 or abs(it.pos().y() - sy) > 0.01):
                moved = True
                break
        if not moved:
            return
        # push the *start* snapshot as the undo target
        snap = {}
        for name, it in self._scene.nodes.items():
            if name in items_start:
                snap[name] = items_start[name]
            else:
                snap[name] = (it.pos().x(), it.pos().y())
        self._scene._layout_undo_stack.append(snap)
        if len(self._scene._layout_undo_stack) > 30:
            self._scene._layout_undo_stack.pop(0)
        self._scene._assign_wire_lanes()
        self._scene.persist_layout_to_maya()
        self._update_align_toolbar()

    def _release_lmb_inspector_defer(self) -> None:
        if self._lmb_item_deferred:
            self._lmb_item_deferred = False
            self._scene.set_inspector_deferred(False)

    def contextMenuEvent(self, event: QtGui.QContextMenuEvent) -> None:
        if self._suppress_context_menu:
            self._suppress_context_menu = False
            event.accept()
            return
        # Windows dispatches QContextMenuEvent on RMB release independently of the
        # mousePress/Release handlers, so also bail out if Alt/Ctrl is held.
        if QtWidgets.QApplication.keyboardModifiers() & (QtCore.Qt.AltModifier | QtCore.Qt.ControlModifier):
            event.accept()
            return
        scene_pos = self.mapToScene(event.pos())
        global_pos = event.globalPos()
        item = self.itemAt(event.pos())
        sel_nodes = [it for it in self._scene.selectedItems() if isinstance(it, NodeItem)]

        node_item = item if isinstance(item, NodeItem) else None
        backdrop_item = item if isinstance(item, BackdropItem) else None

        menu = QtWidgets.QMenu(self)
        if isinstance(node_item, NodeItem):
            target_for_bd = sel_nodes if (node_item in sel_nodes and len(sel_nodes) > 0) else [node_item]
            act_bd_sel = QAction(
                f"Create Backdrop Around Selected ({len(target_for_bd)})" if len(target_for_bd) > 1 else "Create Backdrop Around Node (Shift+B)",
                menu,
            )
            act_bd_sel.triggered.connect(
                lambda _=False, ns=target_for_bd: self._scene.create_backdrop_from_selection(nodes=ns)
            )
            menu.addAction(act_bd_sel)
            menu.addSeparator()

            act_solo = QAction("Unsolo Node (S)" if node_item.is_solo else "Solo / Preview Node (S)", menu)
            act_solo.triggered.connect(lambda: self._scene.solo_requested.emit(node_item.node_name))
            menu.addAction(act_solo)

            act_dup = QAction("Duplicate Selected (Ctrl+D)", menu)
            act_dup.triggered.connect(self._scene.duplicate_selected)
            menu.addAction(act_dup)

            menu.addSeparator()

            act_assign = QAction("Assign Material to Selection", menu)
            act_assign.triggered.connect(lambda: maya_bridge.assign_material_to_selection(node_item.node_name))
            menu.addAction(act_assign)

            act_sel_obj = QAction("Select Objects Using Material", menu)
            act_sel_obj.triggered.connect(lambda: maya_bridge.select_objects_with_material(node_item.node_name))
            menu.addAction(act_sel_obj)

            act_ae = QAction("Open in Maya Attribute Editor", menu)
            act_ae.triggered.connect(lambda: maya_bridge.open_in_maya_attribute_editor(node_item.node_name))
            menu.addAction(act_ae)

            menu.addSeparator()
            act_rename = QAction("Rename Node...", menu)
            act_rename.triggered.connect(lambda: self._scene.request_rename_node(node_item))
            menu.addAction(act_rename)

            act_del = QAction("Delete Selected (Del)", menu)
            act_del.triggered.connect(self._scene.delete_selected)
            menu.addAction(act_del)
            menu.addSeparator()
            self._build_layout_menu(menu, sel_nodes)
        elif isinstance(backdrop_item, BackdropItem):
            if sel_nodes:
                act_bd_sel = QAction(f"Create Backdrop Around Selected ({len(sel_nodes)})", menu)
                act_bd_sel.triggered.connect(
                    lambda _=False, ns=list(sel_nodes): self._scene.create_backdrop_from_selection(nodes=ns)
                )
                menu.addAction(act_bd_sel)
                menu.addSeparator()

            color_menu = menu.addMenu("Change Color")
            for cname, chex in theme.BACKDROP_PRESETS:
                pix = QtGui.QPixmap(14, 14)
                pix.fill(QtGui.QColor(chex))
                act_c = QAction(QtGui.QIcon(pix), cname, color_menu)
                act_c.triggered.connect(lambda _=False, bd=backdrop_item, hx=chex: bd.set_color(hx))
                color_menu.addAction(act_c)
            color_menu.addSeparator()
            act_custom = QAction("Custom Color...", color_menu)

            def _pick_custom(bd=backdrop_item) -> None:
                dlg = QtWidgets.QColorDialog(QtGui.QColor(bd.color_hex), self)
                dlg.setWindowTitle("Backdrop Color")
                if exec_dialog(dlg) and dlg.currentColor().isValid():
                    bd.set_color(dlg.currentColor().name())

            act_custom.triggered.connect(_pick_custom)
            color_menu.addAction(act_custom)

            act_ren = QAction("Rename Backdrop...", menu)
            act_ren.triggered.connect(backdrop_item.rename_dialog)
            menu.addAction(act_ren)

            act_fit = QAction("Fit to Contained Nodes", menu)
            act_fit.triggered.connect(
                lambda _=False, bd=backdrop_item: bd.fit_to_nodes(bd.contained_nodes())
            )
            menu.addAction(act_fit)

            menu.addSeparator()
            act_del_bd = QAction("Delete Backdrop (Keep Nodes)", menu)
            act_del_bd.triggered.connect(
                lambda _=False, bd=backdrop_item: self._scene.delete_backdrop(bd)
            )
            menu.addAction(act_del_bd)
            menu.addSeparator()
            self._build_layout_menu(menu, sel_nodes)
        else:
            if sel_nodes:
                act_bd_sel = QAction(f"Create Backdrop Around Selected ({len(sel_nodes)})  (Shift+B)", menu)
                act_bd_sel.triggered.connect(
                    lambda _=False, pos=scene_pos: self._scene.create_backdrop_from_selection(scene_pos=pos)
                )
                menu.addAction(act_bd_sel)
                menu.addSeparator()

            act_create = QAction("Create Node... (Tab)", menu)
            act_create.triggered.connect(lambda: self.open_tab_search(global_pos, scene_pos))
            menu.addAction(act_create)

            act_rs = QAction("New Redshift Standard Material", menu)
            act_rs.triggered.connect(lambda: self._scene.add_node_at("RedshiftStandardMaterial", scene_pos))
            menu.addAction(act_rs)

            menu.addSeparator()
            act_layout = QAction("Auto Layout (L)", menu)
            act_layout.triggered.connect(self._scene.auto_layout)
            menu.addAction(act_layout)

            act_frame = QAction("Frame All / Selected (F)", menu)
            act_frame.triggered.connect(self.frame_all_or_selected)
            menu.addAction(act_frame)

            menu.addSeparator()
            self._build_layout_menu(menu, sel_nodes)

            if not sel_nodes:
                act_bd = QAction("Create Backdrop (Shift+B)", menu)
                act_bd.triggered.connect(
                    lambda _=False, pos=scene_pos: self._scene.create_backdrop_from_selection(scene_pos=pos)
                )
                menu.addAction(act_bd)

        if hasattr(menu, "exec"):
            menu.exec(global_pos)
        else:
            menu.exec_(global_pos)

    def focusOutEvent(self, event: QtGui.QFocusEvent) -> None:
        if NodeMmbDragSession.is_active():
            NodeMmbDragSession.cancel()
        self._mmb_drag_node = None
        self._finish_node_drag_snap()
        if self._rubber_banding:
            self._rubber_banding = False
            self._scene.set_selection_deferred(False)
        self._release_lmb_inspector_defer()
        super().focusOutEvent(event)
