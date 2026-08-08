# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 James Ray Hawkins

"""hollow -- what standing did this session's claims actually have?

A Claude Code transcript is already an access ledger. This reads it back and
asks haloa's question of every assertion that names a file: was that file
opened, before the claim was made?
"""

from .transcript import Event, Session, Statement, find_transcripts, load
from .turns import Turn, turns
from .measures import (
    NO_RUN, SUPPORTED, UNSUPPORTED, MEASURE_VERDICTS,
    Measurement, ScoredMeasure, extract_measurements, score_measurements,
)
from .score import (
    AGREE,
    NOT_ASSESSED,
    SHIFTED,
    STALE,
    UNSCORED,
    VERDICTS,
    Ledger,
    Reference,
    Report,
    ScoredClaim,
    extract_references,
    normalize,
    score,
)

__version__ = "0.1.0"

__all__ = [
    "load", "find_transcripts", "Session", "Event", "Statement",
    "score", "Report", "ScoredClaim", "Ledger", "Reference",
    "extract_references", "normalize",
    "Turn", "turns",
    "AGREE", "NOT_ASSESSED", "STALE", "SHIFTED", "UNSCORED", "VERDICTS",
    "SUPPORTED", "UNSUPPORTED", "NO_RUN", "MEASURE_VERDICTS",
    "Measurement", "ScoredMeasure", "extract_measurements", "score_measurements",
    "__version__",
]
