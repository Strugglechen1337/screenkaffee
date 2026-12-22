"""screenkaffee — independent screenshot application."""
import os

__version__ = "1.3.5"

# numpy reserviert beim Laden sonst je Prozessorkern Speicher für Matrizenrechnung, die hier nicht vorkommt
# (12 Kerne: 350 MB). Muss vor dem ersten „import numpy“ stehen.
os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")

