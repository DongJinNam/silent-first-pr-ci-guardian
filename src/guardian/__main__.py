"""``python -m guardian ...`` delegates to the replay runner CLI."""

from .runner import main

if __name__ == "__main__":
    raise SystemExit(main())
