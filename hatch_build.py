"""Hatch build hook that bundles the built web UI into the published artifacts.

``npm run build --prefix frontend`` writes the Vite build to ``frontend/dist``.
The wheel serves that build from ``hachi/webui/dist``, so an installed Hachi needs
neither Node nor a source checkout. The sdist keeps the build at
``frontend/dist``, where this hook finds it again when the wheel is built from the
sdist, which is what ``uv build`` does.

Both copies are generated and git-ignored, and the hook registers them only when
the frontend has been built. A build without one, such as ``uv sync`` on a machine
that has no Node, must still produce an installable package.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from hatchling.builders.hooks.plugin.interface import BuildHookInterface

WEBUI_SOURCE = "frontend/dist"
WHEEL_DESTINATION = "hachi/webui/dist"
SDIST_DESTINATION = "frontend/dist"


class WebUIBuildHook(BuildHookInterface):
    """Add the built web UI to the artifact that is being built."""

    PLUGIN_NAME = "custom"

    def initialize(self, version: str, build_data: dict[str, Any]) -> None:
        """Register ``frontend/dist`` with the artifact, when the frontend was built."""
        if not (Path(self.root) / WEBUI_SOURCE).is_dir():
            return
        destination = WHEEL_DESTINATION if self.target_name == "wheel" else SDIST_DESTINATION
        build_data["force_include"][WEBUI_SOURCE] = destination
