"""Single-turn client; use --session-id to continue a saved conversation."""
from app.cli import single_main

if __name__ == "__main__":
    raise SystemExit(single_main())
