"""Outage forecasts learned from recent supply history, behind the same interface as forecast.RiskModel.

A model is fitted with `fit(events, regimes, n_days)` and reads only days < n_days. Events use global slot numbers
(day * 96 + slot); a cut still running at the fit boundary is cut off there, so nothing after it leaks in.

History rule: the last WINDOW_DAYS complete days, or every day there is when the record is shorter. With no day at all
the sampled mask holds only the cuts announced day-ahead, and `durations()` is empty (control.outage_survival then
rests on its prior).
"""
from __future__ import annotations
import numpy as np

from .config import SLOTS_PER_DAY as N

WINDOW_DAYS = 60                  # ASM
BLOCK_SLOTS = 24                  # 6 h blocks for the time-of-day variant (ASM)


def _down_days(events, lo, hi):
    """[hi - lo, N] mask of the days lo..hi-1, built only from events starting before day hi."""
    down = np.zeros(hi * N, bool)
    for e in events:
        if e["start"] < hi * N:
            down[max(e["start"], 0): min(e["start"] + e["dur"], hi * N)] = True
    return down[lo * N:].reshape(hi - lo, N)


class RollingOutageModel:
    """Replay of whole past days: each sample is the down-mask of one of the last 60 days, drawn uniformly."""

    name = "rolling60"

    def __init__(self):
        self.history_days, self.n_days, self.window, self.events = 0, 0, WINDOW_DAYS, []
        self.all_days = self.unannounced_days = np.zeros((0, N), bool)
        self._durations = np.zeros(0, int)

    @classmethod
    def fit(cls, events, regimes, n_days, window=WINDOW_DAYS):
        m = cls()
        hi = max(int(n_days), 0)
        lo = max(hi - window, 0)
        m.n_days, m.history_days = hi, hi - lo
        m.events, m.window = list(events), window
        m.all_days = _down_days(events, lo, hi)
        m.unannounced_days = _down_days([e for e in events if not e.get("announced")], lo, hi)
        m._durations = np.array([min(e["dur"], hi * N - e["start"]) for e in events if lo * N <= e["start"] < hi * N], int)
        return m

    def as_of(self, n_days):
        """The same kind of model refitted on the days before n_days, from the event list it was given. Only meaningful when
        those events share their day numbering with the days being forecast (a site's own record)."""
        return type(self).fit(self.events, None, n_days, self.window)

    def durations(self):
        return self._durations

    def _days(self, known_events):
        # with a day-ahead list, announced cuts are certain and listed there: history supplies only the rest
        return self.all_days if known_events is None else self.unannounced_days

    def _sample(self, rng, S, pool):
        if not len(pool):
            return np.zeros((S, N), bool)
        return pool[rng.integers(0, len(pool), S)].copy()

    def sample_masks(self, rng, S, regime, known_events=None):
        """[S, N] down-mask for one target day. `regime` is ignored: the 60 days are not split by weather."""
        mask = self._sample(rng, S, self._days(known_events))
        for st, du in known_events or []:
            mask[:, max(st, 0): max(st + du, 0)] = True
        return mask


class TimeOfDayOutageModel(RollingOutageModel):
    """The same 60 days, but each 6-hour block of a sample comes from its own randomly drawn day."""

    name = "rolling60_tod"

    def _sample(self, rng, S, pool):
        if not len(pool):
            return np.zeros((S, N), bool)
        day = rng.integers(0, len(pool), (S, N // BLOCK_SLOTS)).repeat(BLOCK_SLOTS, axis=1)
        return pool[day, np.arange(N)]


# The forecaster in use. Chosen on the tune split (days 22-28); see PROGRESS.md.
DEFAULT = "rolling60_tod"


def fit_default(events, regimes, n_days):
    if DEFAULT == "RiskModel":
        from .forecast import RiskModel
        return RiskModel.fit([e for e in events if e["day"] < n_days], regimes[:n_days], n_days)
    return dict(rolling60=RollingOutageModel, rolling60_tod=TimeOfDayOutageModel)[DEFAULT].fit(events, regimes, n_days)


def aci_level(level, q, covered, gamma):
    """One step of adaptive conformal inference (Gibbs and Candes, 2021) on the quantile level used for target coverage q:
    raise it after a miss, lower it after a hit, so that long-run coverage is pulled towards q."""
    return float(np.clip(level + gamma * (q - float(covered)), 0.0, 1.0))
