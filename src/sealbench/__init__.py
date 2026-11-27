"""sealbench: a commitment protocol for honest benchmark evaluation.

The seal is a commitment, not secrecy. Every artefact that could be tuned
after seeing results (generator, scorer, evaluator, thresholds, labels,
scores) is hashed and committed to git *before* the next step may run.
"""

from .errors import (
    CompletenessError,
    DirtyTreeError,
    HashMismatchError,
    LabelsReadableError,
    ProtocolOrderError,
    SealError,
)

__version__ = "0.1.0"

__all__ = [
    "__version__",
    "SealError",
    "DirtyTreeError",
    "HashMismatchError",
    "LabelsReadableError",
    "CompletenessError",
    "ProtocolOrderError",
]
