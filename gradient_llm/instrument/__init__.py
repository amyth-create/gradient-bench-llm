"""The instrument: the one seam between the loop and a data system.

    manual       the analyst runs the method and uploads the export (the app as it always was)
    chromeleon   Thermo Scientific Chromeleon 7, through bridge/ChromeleonBridge
    simulated    no instrument at all; for the tests and for --demo
"""
from .base import (DEFAULTS, LIVE, MATERIAL, MODES, UNSURE, Instrument, InstrumentError, clean, is_live, missing,
                   report, wash)
from .chromeleon import Chromeleon
from .simulated import Simulated

__all__ = ["DEFAULTS", "LIVE", "MATERIAL", "MODES", "UNSURE", "Instrument", "InstrumentError", "clean", "is_live",
           "missing", "report", "wash",
           "Chromeleon", "Simulated"]
