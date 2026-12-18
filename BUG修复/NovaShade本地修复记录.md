# StormShade / NovaShade 本地修复记录

记录我们对第三方 StormShade（`D:\Documents\maya\Stormvn_Hypershade`，包名 `novashade`）所做的修复。
**原作者更新后若以下现象复现，请按本文件逐项重新应用补丁。**

---

## 补丁 1：Maya 2022（Python 3.7）导入崩溃

- **文件**：`novashade/inspector_panel.py`
- **报错**：`TypeError: 'type' object is not subscriptable`（line 14）
- **原因**：Maya 2022 自带 Python 3.7.7。`from __future__ import annotations` 只延迟函数/类注解，**不延迟模块级赋值**；`AttrSpec = tuple[str, str, tuple[float, float] | None, str]` 在 3.7 下执行即报错。
- **修法**：
  - import 行补充 `Optional, Tuple`（`from typing import Any, Callable, Optional, Tuple`）
  - `AttrSpec = Tuple[str, str, Optional[Tuple[float, float]], str]`
- **检查点**：`AttrSpec =` 这一行不出现 `tuple[`、`|` 语法。

---

## 补丁 2：Alt+RMB 缩放不以指针为中心 / 缩放漂移

- **文件**：`novashade/graph_view.py`（`GraphView` 类）
- **现象**：按住 Alt+右键上下拖动缩放时，画面顺着鼠标方向滑移，不是从按下处缩放。
- **原因**：视图使用 `setTransformationAnchor(AnchorUnderMouse)`，Qt 的锚点是“**当前**指针下的场景点”。Alt+RMB 拖动时指针本身在移动，锚点随之漂移。
- **修法**：
  1. 构造函数（原 `AnchorUnderMouse`）与 `_frame_items()` 结尾，全部改为 `QGraphicsView.NoAnchor`。检查点：文件中不应再出现 `AnchorUnderMouse`。
  2. `__init__` 增加 `self._zoom_anchor_view = QtCore.QPoint()`。
  3. 新增方法 `_zoom_at(self, anchor_view, factor)`：
     ```python
     anchor_scene = self.mapToScene(anchor_view)
     self.scale(factor, factor)
     new_view = self.viewportTransform().map(anchor_scene)
     dx = int(round(new_view.x() - anchor_view.x()))
     dy = int(round(new_view.y() - anchor_view.y()))
     if dx: hb = self.horizontalScrollBar(); hb.setValue(hb.value() + dx)
     if dy: vb = self.verticalScrollBar(); vb.setValue(vb.value() + dy)
     ```
  4. `mousePressEvent` 的 Alt+RMB 分支记录 `self._zoom_anchor_view = QtCore.QPoint(pos)`。
  5. `mouseMoveEvent` 的 `_zooming` 分支把 `self.scale(factor, factor)` 换成 `self._zoom_at(self._zoom_anchor_view, factor)`（锚点固定在按下的视口像素，不随鼠标移动）。
  6. `wheelEvent` 同样改用 `self._zoom_at(event_pos(event), factor)`，滚轮缩放也精准对准指针。

---

## 补丁 3：所有右键类操作（Alt+RMB 缩放 / Ctrl+RMB 刀切等）都会弹出右键菜单

- **文件**：`novashade/graph_view.py`（`GraphView` 类）
- **原因**：Windows 上 Qt 在右键**释放**时单独派发 `QContextMenuEvent`，与 `mousePressEvent/mouseReleaseEvent` 里是否 `accept()` 无关。原代码只有“粘性连线 RMB 取消”分支设置了 `_suppress_context_menu`，Alt+RMB 缩放、Ctrl+RMB 刀切两条分支都没设，且释放分支也没补。
- **修法**：
  1. `mousePressEvent` 开头重置 `self._suppress_context_menu = False`（防止残留 True 吞掉下一次正常右键菜单）。
  2. Alt+RMB 缩放分支、Ctrl+RMB 刀切分支均置 `self._suppress_context_menu = True`。
  3. `mouseReleaseEvent` 的 `_zooming` 分支、`_cutting` 分支也补 `self._suppress_context_menu = True`。
  4. `contextMenuEvent` 开头在检查 `_suppress_context_menu` 之后补兜底：
     ```python
     if QtWidgets.QApplication.keyboardModifiers() & (QtCore.Qt.AltModifier | QtCore.Qt.ControlModifier):
         event.accept()
         return
     ```

---

## 快速回归检查（作者更新后照着核对）

- `grep "AnchorUnderMouse" novashade/graph_view.py` → 0 命中
- `graph_view.py` 中存在 `def _zoom_at`，且 `wheelEvent` / `_zooming` 分支都调用它
- `mousePressEvent` 里 Alt+RMB 与 Ctrl+RMB 分支各有 `self._suppress_context_menu = True`
- `contextMenuEvent` 里有 `QApplication.keyboardModifiers()` 兜底
- `inspector_panel.py` 的 `AttrSpec` 不含 `tuple[` 与 `|`
- Maya 2022 下 `F:\Program Files\Autodesk\Maya2022\bin\mayapy.exe` 可正常 import `novashade.graph_view`
---

## 功能增补：上下游节点选择快捷键（对齐 Maya Node Editor）

- **文件**：
ovashade/graph_view.py
- **新增快捷键**（无 Ctrl/Alt/Shift 修饰时）：` , ` 选择上游、` . ` 选择下游、` / ` 同时选择上下游；在已选节点基础上扩展选择（保留原选中节点），结果同步到 Inspector 面板。
- **实现**：
  - GraphScene.select_connected_nodes(upstream, downstream) -> (新增数量, 是否有选中)：基于当前画布 self.wires 建正/反向邻接表做 BFS；批量选中时用 set_selection_deferred(True/False) 包裹，避免逐个节点触发刷新。
  - GraphView._select_connected()：调用上面方法并在状态栏提示 “Selected N connected upstream/downstream node(s)”。
  - GraphView.keyPressEvent()：Key_Comma / Key_Period / Key_Slash 分支。
- **说明**：仅遍历当前画布里已显示的节点连线，不会自动从 Maya 场景补载未显示的节点。

---

## 功能增补：节点排列增强 第一步（对齐/分布 + 拖动智能吸附 + 布局撤销）

参考 ComfyUI-Smart-Guides（MIT）思路提取，未引入外部依赖。适配 Maya 2022(Py3.7)/2026。

- **新增文件**：
  - `novashade/layout_tools.py`：纯 Python 逻辑（无 Qt/Maya），含 `Box`、`align_changes`、`distribute_changes`（按 lane/列·行 分组的等距算法）、`action_state`、`solve_drag_snap`（连线拉平优先、节点边/相邻吸附、8px 进入/14px 离开滞回、scope 过滤、辅助线生成）。
  - `novashade/layout_ui.py`：`AlignmentToolbar` 选区浮动工具条，8 个 24×24 按钮（上排：左/水平居中/右/水平分布；下排：顶/垂直居中/底/垂直分布），QPainter 画图标，三态（可用/已对齐·已分布高亮禁用/不可用）。
- **修改文件**：
  - `novashade/graph_view.py`
    - `GraphScene`：新增 `_layout_undo_stack`（最多 30 步）、`_push_layout_undo`、`undo_last_layout`、`layout_action_states`、`run_layout_action`；`auto_layout` 开头也压入撤销快照。
    - `GraphView`：创建工具条并随选区显示（选区内节点移动/滚动/缩放/窗口变化时跟随重算位置，拖拽时隐藏）；右键菜单新增 `Align` / `Distribute` 子菜单、`Undo Last Layout`、`Smart Guides` 开关（Enable Smart Guides / Snap: Flatten Wires / Snap: Align Edges & Adjacency）。
    - 左键拖动节点：`mousePressEvent` 记录待拖状态 → 移动超过阈值开始吸附会话，按选区整体计算原始位移 + 吸附偏移；通过 `scene._drag_snap_offset` 注入，并在 `drawForeground` 画 1px 蓝色辅助线；**按住 Shift 临时关闭吸附**；松手后若位置确有变化则压布局撤销栈并 `persist_layout_to_maya()`。
  - `novashade/graph_items.py`：`NodeItem.itemChange` 增加 `ItemPositionChange` 分支，对正在拖动的节点叠加 `scene._drag_snap_offset`（不改 Qt 默认拖动与多选点击语义）。
  - `novashade/history.py`：`DEFAULT_UI_PREFS` 增加 `smart_guides / snap_wires / snap_edges / snap_distance(8) / snap_scope(0)`，存入 `novashade_history.json`。
- **说明/边界**：第一步仅处理 NodeItem 拖动吸附；Backdrop 本体/子节点拖动吸附、分布间隙拖柄、Backdrop 角缩放吸附、按钮 done 态拖柄联动归第二步。`等宽/等高` 未做（StormShade 节点宽度固定）。
- **验证**：mayapy 3.7.7 下 ast 检查全部通过；离屏 QApplication 冒烟测试验证：`align_changes`、lane `distX` 等距、工具条显示与按钮状态、对齐执行与撤销恢复、`itemChange` 吸附偏移注入、Shift 关闭吸附与辅助线清理、辅助线坐标正确。
- **快速回归检查**：
  - `novashade/layout_tools.py` 可被 `mayapy` 直接 import 且无 Qt 依赖
  - 选中 ≥2 个节点时工具条出现在选区上方；`distX/distY` 少于 3 条 lane 时为禁用态
  - 拖动节点靠近其他节点边缘或连线可拉平时吸附并出现蓝色辅助线；按住 Shift 拖动不吸附
  - 右键画布/节点/Backdrop 菜单能看到 Align / Distribute / Undo Last Layout / Smart Guides
