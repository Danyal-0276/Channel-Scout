"""Support python -m channel_scout.cli for local and scheduled job invocations."""

from .entrypoint import main

if __name__ == "__main__":
    raise SystemExit(main())
