"""Importing the SDK loads the SDK, not every tool and channel Hachi ships."""

import json
import subprocess
import sys

# ToolSpec's module, and the memory tools it registers itself.
REGISTRATION_MODULES = {
    "hachi.tools.registration",
    "hachi.tools.memory_tools",
    "hachi.tools.keyword_memory_tools",
}


def test_importing_the_sdk_does_not_load_the_tool_modules() -> None:
    # BB-168: hachi.sdk re-exports ToolSpec, and the module that defines it also held
    # the whole tool table, so importing the SDK loaded every tool and channel module.
    code = (
        "import json, sys\n"
        "import hachi.sdk\n"
        "print(json.dumps(sorted(m for m in sys.modules if m.startswith('hachi.'))))\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, check=True
    )
    loaded = json.loads(result.stdout)

    tool_modules = [
        m for m in loaded if m.startswith("hachi.tools.") and m not in REGISTRATION_MODULES
    ]
    assert tool_modules == []
    assert [m for m in loaded if m.startswith("hachi.channels")] == []
