"""Cache incrementale dei transcript e cache su stat per file piccoli.

Pensata per i collector a lunga esecuzione: invece di rileggere ogni volta la
coda di 16 MiB di ogni transcript e rifare `json.loads` di ogni riga, si
conservano le voci compatte (`parse_line`) delle righe complete gia' viste e
si analizzano solo i byte aggiunti. Il risultato di `normalize` e' identico a
quello di `normalizer_module.normalize_transcript(path)`.

Le istanze non sono thread-safe: ogni thread deve usare cache proprie.
"""

import os
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from types import ModuleType

from . import claude_transcript_normalizer as _base


@dataclass
class _State:
    dev: int
    ino: int
    size: int
    mtime_ns: int
    # Offset dell'inizio della prima riga non ancora completata (dopo l'ultimo \n).
    offset: int
    # Byte da `offset` a `size`: riga finale senza \n, mai analizzata in cache.
    tail: bytes = b""
    # (line_start, entry) delle sole righe complete; ordinate per line_start.
    entries: list[tuple[int, object]] = field(default_factory=list)
    chars: int = 0
    mtime: float = 0.0

    @property
    def weight(self) -> int:
        return self.chars + len(self.tail)


def _parse_pieces(module: ModuleType, raw: bytes) -> list[object]:
    """Decodifica come read_tail (errors=ignore + splitlines) e analizza ogni pezzo."""
    parsed = []
    for piece in raw.decode("utf-8", errors="ignore").splitlines():
        entry = module.parse_line(piece)
        if entry is not None:
            parsed.append(entry)
    return parsed


class IncrementalTranscriptCache:
    def __init__(
        self,
        normalizer_module: ModuleType,
        *,
        max_entries: int = 64,
        max_cached_chars: int = 48 * 1024 * 1024,
    ) -> None:
        self._module = normalizer_module
        self._max_entries = max_entries
        self._max_chars = max_cached_chars
        self._states: OrderedDict[Path, _State] = OrderedDict()

    def normalize(self, path: Path) -> dict[str, object]:
        stat = os.stat(path)
        state = self._states.get(path)
        if state is not None and not (
            state.dev == stat.st_dev and state.ino == stat.st_ino and stat.st_size >= state.size
        ):
            state = None
        if state is not None and state.size == stat.st_size and state.mtime_ns == stat.st_mtime_ns:
            self._states.move_to_end(path)
            return self._result(state, stat.st_mtime)
        try:
            if (
                state is not None
                and stat.st_size > state.size
                and state.offset >= max(0, stat.st_size - _base.MAX_SOURCE_BYTES)
            ):
                state = self._extend(path, state)
            else:
                state = self._rebuild(path)
        except BaseException:
            self._states.pop(path, None)
            raise
        self._states[path] = state
        self._states.move_to_end(path)
        self._evict(path)
        return self._result(state, state.mtime)

    def _rebuild(self, path: Path) -> _State:
        with path.open("rb") as handle:
            stat = os.fstat(handle.fileno())
            start = max(0, stat.st_size - _base.MAX_SOURCE_BYTES)
            handle.seek(start)
            raw = handle.read(stat.st_size - start)
        state = _State(stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, start)
        state.mtime = stat.st_mtime
        self._scan(state, raw, start)
        return state

    def _extend(self, path: Path, state: _State) -> _State:
        with path.open("rb") as handle:
            stat = os.fstat(handle.fileno())
            if stat.st_ino != state.ino or stat.st_dev != state.dev or stat.st_size < state.size:
                return self._rebuild(path)
            handle.seek(state.offset)
            raw = handle.read(stat.st_size - state.offset)
        base = state.offset
        state.size = stat.st_size
        state.mtime_ns = stat.st_mtime_ns
        state.mtime = stat.st_mtime
        self._scan(state, raw, base)
        return state

    def _scan(self, state: _State, raw: bytes, base: int) -> None:
        """Analizza le righe complete di `raw` (che inizia a `base`) e avanza l'offset."""
        last_newline = raw.rfind(b"\n")
        if last_newline >= 0:
            position = base
            for chunk in raw[:last_newline].split(b"\n"):
                line_start = position
                position += len(chunk) + 1
                for entry in _parse_pieces(self._module, chunk):
                    state.entries.append((line_start, entry))
                    state.chars += entry.chars
        state.offset = base + last_newline + 1
        state.tail = raw[last_newline + 1 :]
        window_start = max(0, state.size - _base.MAX_SOURCE_BYTES)
        if window_start > 0:
            kept = [item for item in state.entries if item[0] > window_start]
            if len(kept) != len(state.entries):
                state.entries = kept
                state.chars = sum(entry.chars for _, entry in kept)

    def _evict(self, current: Path) -> None:
        while self._states and (
            len(self._states) > self._max_entries
            or sum(item.weight for item in self._states.values()) > self._max_chars
        ):
            oldest = next(iter(self._states))
            del self._states[oldest]
            if oldest == current:
                break

    def _result(self, state: _State, mtime: float) -> dict[str, object]:
        window_start = max(0, state.size - _base.MAX_SOURCE_BYTES)
        entries = [entry for _, entry in state.entries]
        # La riga finale incompleta segue la stessa regola di finestra delle altre.
        if state.tail and (window_start == 0 or state.offset > window_start):
            entries.extend(_parse_pieces(self._module, state.tail))
        return self._module.assemble(entries, window_start > 0, mtime)


class StatCache[T]:
    """Memoizza `loader(path)` finche' (st_dev, st_ino, size, mtime_ns) non cambia.

    I valori restituiti sono condivisi fra le chiamate: i chiamanti devono
    trattarli in sola lettura.
    """

    def __init__(self, loader: Callable[[Path], T], *, max_entries: int = 1024) -> None:
        self._loader = loader
        self._max_entries = max_entries
        self._items: OrderedDict[Path, tuple[tuple[int, int, int, int], T]] = OrderedDict()

    def get(self, path: Path) -> T:
        stat = os.stat(path)
        signature = (stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns)
        cached = self._items.get(path)
        if cached is not None and cached[0] == signature:
            self._items.move_to_end(path)
            return cached[1]
        self._items.pop(path, None)
        value = self._loader(path)
        self._items[path] = (signature, value)
        while len(self._items) > self._max_entries:
            self._items.popitem(last=False)
        return value
