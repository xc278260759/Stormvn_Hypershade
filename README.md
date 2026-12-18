# StormShade — Modern Shader Graph for Maya (Redshift Edition)

A lightweight, fast, standalone Hypershade replacement written in PySide6/PySide2 + Maya Python API 2.0 (`OpenMaya`), created by **Stormvn** to eliminate Hypershade lag and modernize node creation with **Redshift** as the default workflow.

## Key Features
- **Zero Hypershade / AEtemplate Lag:** Pure Qt `QGraphicsView` graph (`DeviceCoordinateCache`) + native Qt Quick Inspector + direct disk thumbnail preview on `file` nodes.
- **Open & Accessible Nodes (Smart Ports):** Automatically exposes the most-used inputs/outputs on Redshift & Maya nodes (`base_color`, `metalness`, `refl_roughness`, `bump_input`, etc.), plus a **`+` button** on every node header to toggle any Maya attribute on demand.
- **Inline Controls:** Clickable color swatches directly on unconnected color ports, numeric badges on floats, and double-click node headers to rename.
- **`Tab` Quick Search + History:** Press `Tab` anywhere in the graph to search with CamelCase/acronym fuzzy matching (`rsm` → `RedshiftStandardMaterial`, `rsb` → `RedshiftBumpMap`, `rscc` → `RedshiftColorCorrection`), showing **Recently Used** nodes (saved to Maya `prefs/novashade_history.json`) and pinned **★ Favorites** immediately when opened.
- **Smart Auto-Channel Wiring:** Dragging a color output (e.g. `outColor`) onto a scalar input (e.g. `refl_roughness`) automatically adapts to `.outColorR`. Dragging a wire onto empty space opens context-aware `Tab` search and auto-connects the new node.
- **Fast Graph Tools:** `Ctrl + Right-Drag` knife wire cutter, `L` auto-layout, `F` frame, `Shift + B` backdrop grouping, and persistent scene layout via Maya `fileInfo`.

## Launch in Maya Script Editor (Python)
```python
import sys
p = r"D:\AI Tools\Stormvn_Hypershade"
if p not in sys.path:
    sys.path.insert(0, p)

import novashade
novashade.launch()
```

## Add 1-Click Shelf Button
Run `install_to_maya.py` inside Maya Script Editor:
```python
import sys
sys.path.insert(0, r"D:\AI Tools\Stormvn_Hypershade")
import install_to_maya
install_to_maya.add_shelf_button()
```
