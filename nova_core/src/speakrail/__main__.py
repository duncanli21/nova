# Modified by the Nova project; see nova_core/CHANGES.md.
from .nova_config import SettingsError

try:
    from .cli import main
except SettingsError as e:     # names the file and key: one line, no traceback; 1 is setup to fix
    print(f"Error   {e}", flush=True)
    raise SystemExit(1)

raise SystemExit(main())
