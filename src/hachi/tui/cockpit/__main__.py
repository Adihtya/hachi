"""Run the Hachi Cockpit as a standalone surface.

    python -m hachi.tui.cockpit                          # offline / placeholder data
    python -m hachi.tui.cockpit --base-url URL --token T # live, against a gateway

The cockpit is REST-only: with ``--base-url`` (or ``HACHI_GATEWAY_URL``) it talks
to a running ``hachi gateway`` over HTTP; without one it renders representative
placeholder data so the surface is always demonstrable.

``hachi run`` launches the same cockpit through ``hachi.cli.main``; this module is
the self-contained entry point.
"""

from __future__ import annotations

import argparse

from hachi.core.config import read_env
from hachi.tui.cockpit.app import CockpitApp


def main() -> None:
    """Parse arguments and run the cockpit app."""
    parser = argparse.ArgumentParser(
        prog="python -m hachi.tui.cockpit",
        description="Run the Hachi Cockpit terminal UI.",
    )
    parser.add_argument(
        "--base-url",
        default=read_env("HACHI_GATEWAY_URL"),
        help="Gateway base URL (e.g. http://127.0.0.1:8787). "
        "Falls back to $HACHI_GATEWAY_URL; omit for offline placeholder mode.",
    )
    parser.add_argument(
        "--token",
        default=read_env("HACHI_GATEWAY_TOKEN"),
        help="Bearer token for the gateway. Falls back to $HACHI_GATEWAY_TOKEN.",
    )
    args = parser.parse_args()

    CockpitApp(base_url=args.base_url, token=args.token).run()


if __name__ == "__main__":
    main()
