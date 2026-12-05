"""Adapter registry. Each ATS module (autopilot/adapters/<ats>.py) registers itself on import."""
import importlib

from autopilot.adapters.base import Adapter

_REGISTRY: dict = {}


def register(cls):
    _REGISTRY[cls.name] = cls
    return cls


def get_adapter(ats: str) -> Adapter:
    if ats not in _REGISTRY:
        importlib.import_module(f"autopilot.adapters.{ats}")
    return _REGISTRY[ats]()
