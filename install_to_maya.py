"""Optional helper to add a 1-click StormShade launch button to Maya's active shelf."""

from __future__ import annotations

import os
import sys


def add_shelf_button() -> str:
    """Add a 'StormShade' Python shelf button to Maya's currently active shelf."""
    import maya.cmds as cmds
    import maya.mel as mel

    pkg_root = os.path.dirname(os.path.abspath(__file__)).replace("\\", "/")
    command = (
        "import sys\n"
        f"p = r'{pkg_root}'\n"
        "if p not in sys.path:\n"
        "    sys.path.insert(0, p)\n"
        "import novashade\n"
        "novashade.launch()\n"
    )

    top_shelf = mel.eval("$tmpVar = $gShelfTopLevel")
    current_shelf = cmds.tabLayout(top_shelf, query=True, selectTab=True)

    # Avoid duplicate StormShade/Stormvn/NovaShade buttons on the same shelf (skip separators/other controls)
    existing = cmds.shelfLayout(current_shelf, query=True, childArray=True) or []
    for btn in existing:
        if cmds.shelfButton(btn, exists=True) and cmds.shelfButton(btn, query=True, label=True) in ("NovaShade", "Stormvn", "StormShade"):
            cmds.shelfButton(
                btn,
                edit=True,
                label="StormShade",
                imageOverlayLabel="SHADE",
                annotation="Launch StormShade (by Stormvn with AI)",
                command=command,
            )
            mel.eval("saveAllShelves $gShelfTopLevel;")
            return current_shelf

    cmds.shelfButton(
        parent=current_shelf,
        label="StormShade",
        image="render_lambert.png",
        imageOverlayLabel="SHADE",
        annotation="Launch StormShade (by Stormvn with AI)",
        command=command,
        sourceType="python",
    )
    mel.eval("saveAllShelves $gShelfTopLevel;")
    return current_shelf


def onMayaDroppedPythonFile(*args) -> None:
    """Entry point invoked by Maya when install_to_maya.py is dragged into the viewport."""
    import maya.cmds as cmds

    pkg_root = os.path.dirname(os.path.abspath(__file__))
    if pkg_root not in sys.path:
        sys.path.insert(0, pkg_root)

    shelf = add_shelf_button()

    import novashade
    novashade.launch(reload_modules=True)

    try:
        cmds.inViewMessage(
            amg=f"Installed <hl>StormShade</hl> on shelf <hl>{shelf}</hl>.",
            pos="topCenter",
            fade=True,
        )
    except Exception:
        pass


if __name__ == "__main__":
    shelf = add_shelf_button()
    print(f"Added StormShade button to Maya shelf: {shelf}")
