"""Compatibility shim: approve-twice was renamed to Siganta.

New code should import ``siganta``. This package re-exports the public
API so existing ``approve_twice`` imports keep working.
"""
from siganta import *  # noqa: F401,F403
from siganta import __all__, __version__  # noqa: F401
