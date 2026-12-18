"""Caché TTL en memoria compartida por los módulos del portal."""
from __future__ import annotations

import threading
import time
from collections import OrderedDict
from typing import Any


class TTLCache:
    """Caché en memoria con TTL y límite de entradas (para no crecer sin control)."""

    def __init__(self, ttl: int = 60, maxsize: int = 256) -> None:
        self.ttl = ttl
        self.maxsize = maxsize
        self._data: OrderedDict[Any, tuple[float, Any]] = OrderedDict()
        self._lock = threading.Lock()

    def get(self, key: Any) -> Any | None:
        with self._lock:
            item = self._data.get(key)
            if item is None:
                return None
            expira, valor = item
            if expira < time.monotonic():
                self._data.pop(key, None)
                return None
            self._data.move_to_end(key)
            return valor

    def set(self, key: Any, value: Any) -> None:
        with self._lock:
            self._data[key] = (time.monotonic() + self.ttl, value)
            self._data.move_to_end(key)
            while len(self._data) > self.maxsize:
                self._data.popitem(last=False)

    def clear(self) -> None:
        with self._lock:
            self._data.clear()


cache = TTLCache(ttl=60, maxsize=384)
