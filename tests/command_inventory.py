"""Helpers that enumerate every command class shipped in ``sp_mcp_server.commands``."""
from __future__ import annotations

import importlib
import pkgutil
from typing import List, Type

import sp_mcp_server.commands as _commands_pkg
from sp_mcp_server.commands.base import (
    BaseCommand,
    BaseOfflineCommand,
    BaseServermonCommand,
)

_BASES = (BaseCommand, BaseOfflineCommand, BaseServermonCommand)


def _import_all() -> None:
    for mod in pkgutil.walk_packages(_commands_pkg.__path__, _commands_pkg.__name__ + "."):
        importlib.import_module(mod.name)


def _walk(cls: type):
    for sub in cls.__subclasses__():
        yield sub
        yield from _walk(sub)


def all_command_classes() -> List[Type]:
    """Every concrete command class (abstract bases excluded), sorted by tool name."""
    _import_all()
    found = {}
    for base in _BASES:
        for cls in _walk(base):
            if cls.__module__.startswith("sp_mcp_server.commands") and not getattr(
                cls, "__abstractmethods__", None
            ):
                found[cls] = None
    return sorted(found, key=lambda c: (c.__module__, c.__name__))


def instantiate(cls: Type):
    """Build an instance with a ``None`` CLI (properties never touch it)."""
    return cls(None)  # type: ignore[call-arg]
