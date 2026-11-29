"""Bounded JSON Schema compatibility counterexamples, not universal proofs."""
__version__ = '0.1.2'

from .domain import Domain
from .engine import compare
from .io import InputError
from .proof import replay_unsat

__all__ = ['__version__', 'compare', 'Domain', 'InputError', 'replay_unsat']
