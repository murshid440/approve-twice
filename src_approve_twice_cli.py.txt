"""Compatibility shim for ``siganta.cli`` (formerly approve-twice)."""
from siganta.cli import demo, main  # noqa: F401

if __name__ == "__main__":
    raise SystemExit(main())
