"""Process-local request leases for shared model endpoints.

These leases protect ccb's active requests. They do not claim knowledge of
requests from other applications or ownership of an externally managed server.
"""

from __future__ import annotations

import threading
from contextlib import contextmanager

_condition = threading.Condition()
_active: dict[tuple, set[object]] = {}
_unloading: dict[tuple | None, tuple[int, int]] = {}


class ServiceLease:
    def __init__(self, endpoint: tuple, should_stop):
        self.endpoint = endpoint
        self.released = False
        with _condition:
            while endpoint in _unloading or None in _unloading:
                if should_stop():
                    raise RuntimeError("model request cancelled before admission")
                _condition.wait(.05)
            if should_stop():
                raise RuntimeError("model request cancelled before admission")
            _active.setdefault(endpoint, set()).add(self)

    def release(self):
        with _condition:
            if not self.released:
                self.released = True
                leases = _active.get(self.endpoint, set())
                leases.discard(self)
                if not leases:
                    _active.pop(self.endpoint, None)
                _condition.notify_all()


@contextmanager
def idle_service(endpoint: tuple | None = None):
    """Reserve an idle endpoint for unload; new requests wait until it returns."""
    with _condition:
        busy = (bool(_active) if endpoint is None else bool(_active.get(endpoint)))
        thread = threading.get_ident()
        allowed = not busy and all(owner == thread for owner, _depth in _unloading.values())
        if allowed:
            _unloading[endpoint] = (thread, _unloading.get(endpoint, (thread, 0))[1] + 1)
    try:
        yield allowed
    finally:
        if allowed:
            with _condition:
                owner, depth = _unloading[endpoint]
                if depth == 1:
                    _unloading.pop(endpoint)
                else:
                    _unloading[endpoint] = (owner, depth - 1)
                _condition.notify_all()
