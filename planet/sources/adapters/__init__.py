"""Data source adapter implementations."""

from .bugubook import BugubookAdapter
from .buyan import BuyanAdapter
from .holyfox import HolyfoxAdapter, normalize_holyfox_codes
from .local import LocalAdapter
from .miyoushe import DefaultMockMiyousheClient, HygMiyousheClient, MiyousheAdapter
from .mock import MockAdapter
from .xbgd import XbgdAdapter, compute_veg_countdown

__all__ = [
    "BugubookAdapter",
    "BuyanAdapter",
    "DefaultMockMiyousheClient",
    "HolyfoxAdapter",
    "HygMiyousheClient",
    "LocalAdapter",
    "MiyousheAdapter",
    "MockAdapter",
    "XbgdAdapter",
    "compute_veg_countdown",
    "normalize_holyfox_codes",
]
