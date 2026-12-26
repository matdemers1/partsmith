# SPDX-FileCopyrightText: 2026 JLay2026
# SPDX-License-Identifier: MIT
"""
One thread in the geometry kernel at a time (#51).

REST handlers run in a thread pool, and OCCT isn't safe to drive from two
threads: tessellating stores the triangles on the shape itself, so a
render and an export of the same model write to the same place. Every
function that builds, measures, tessellates or intersects shapes is
wrapped in ``one_at_a_time``. The lock is re-entrant, so they can call
each other.
"""

from __future__ import annotations

import functools
import threading

OCCT_LOCK = threading.RLock()


def one_at_a_time(fn):
    @functools.wraps(fn)
    def locked(*args, **kwargs):
        with OCCT_LOCK:
            return fn(*args, **kwargs)

    return locked
