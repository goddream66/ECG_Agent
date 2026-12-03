"""Alias for the original IRIDIA-AF adapter module path."""
import sys

from .data.adapters import iridia_af

sys.modules[__name__] = iridia_af
