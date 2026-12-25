"""Fixed-card preprocessor for the examples application."""

from pathlib import Path

from lucille.core.fileaid import make_preprocess

CARD = Path(__file__).resolve().parent / "data" / "$MEPPROD.data"
preprocess = make_preprocess(card_path=CARD)