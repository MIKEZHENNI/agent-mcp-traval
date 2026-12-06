"""Interactive client; no running API server is required."""
from app.cli import interactive_main

if __name__ == "__main__":
    raise SystemExit(interactive_main())
