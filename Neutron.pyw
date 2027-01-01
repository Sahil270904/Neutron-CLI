"""Launch the Neutron Windows desktop app without a console window.

Double-click this file, or use the Desktop shortcut ``Neutron``
(``.venv\\Scripts\\pythonw.exe Neutron.pyw``).
"""

from __future__ import annotations

import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))


def main() -> int:
    from desktop.main import main as _run

    return _run()


if __name__ == "__main__":
    raise SystemExit(main())
