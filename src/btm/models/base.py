"""Shared primitives for all artifact contracts."""
from __future__ import annotations

import math
from typing import Optional

from pydantic import BaseModel, ConfigDict, model_validator

from btm import SCHEMA_VERSION

# Logistic fit from centipawns to expected winning chances (percentage points),
# the widely used Lichess calibration.
_WINPROB_K = 0.00368208


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Artifact(StrictModel):
    """Every on-disk artifact carries these fields."""

    schema_version: str = SCHEMA_VERSION
    kind: str
    game_id: str


class Score(StrictModel):
    """An engine evaluation from White's perspective.

    Exactly one of `cp` and `mate` is set. `mate` is signed: +n means White
    mates in n, -n means Black mates in n. A terminal checkmate position is
    mate=0 with `mated_side` naming the side that stands mated.
    """

    cp: Optional[int] = None
    mate: Optional[int] = None
    mated_side: Optional[str] = None  # "white" | "black", only with mate == 0

    @model_validator(mode="after")
    def _one_of(self) -> "Score":
        if (self.cp is None) == (self.mate is None):
            raise ValueError("exactly one of cp/mate must be set")
        if self.mate == 0 and self.mated_side not in ("white", "black"):
            raise ValueError("mate=0 requires mated_side")
        if self.mated_side is not None and self.mate != 0:
            raise ValueError("mated_side only valid with mate=0")
        return self

    def white_win_prob(self) -> float:
        """Expected winning chances for White, 0..100."""
        if self.mate is not None:
            if self.mate == 0:
                return 0.0 if self.mated_side == "white" else 100.0
            return 100.0 if self.mate > 0 else 0.0
        cp = max(-3000, min(3000, self.cp or 0))
        return 50.0 + 50.0 * (2.0 / (1.0 + math.exp(-_WINPROB_K * cp)) - 1.0)

    def pov_win_prob(self, white_to_move: bool) -> float:
        wp = self.white_win_prob()
        return wp if white_to_move else 100.0 - wp

    def display(self) -> str:
        if self.mate is not None:
            if self.mate == 0:
                return "1-0#" if self.mated_side == "black" else "0-1#"
            return f"#{self.mate}" if self.mate > 0 else f"#-{abs(self.mate)}"
        sign = "+" if (self.cp or 0) >= 0 else ""
        return f"{sign}{(self.cp or 0) / 100:.2f}"


def win_prob_loss(best: Score, played: Score, white_to_move: bool) -> float:
    """Winning chances thrown away by the mover, in percentage points, >= 0."""
    return max(0.0, best.pov_win_prob(white_to_move) - played.pov_win_prob(white_to_move))
