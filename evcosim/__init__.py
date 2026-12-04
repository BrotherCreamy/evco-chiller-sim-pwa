"""Simulator for EVCO UNI-PRO 3 controller projects."""
from .project import Project

__all__ = ["Controller", "Project", "Plant", "Rig", "Wiring"]


def __getattr__(name):
    # loaded on first use: the browser build of this package has no compiler to run a Controller with
    if name == "Controller":
        from .controller import Controller
        return Controller
    if name in ("Plant", "Rig", "Wiring"):
        from . import plant
        return getattr(plant, name)
    raise AttributeError(name)
