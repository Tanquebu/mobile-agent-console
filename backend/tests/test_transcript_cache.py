import json
import os
import random
from pathlib import Path

import pytest

from app.services import claude_transcript_normalizer as claude
from app.services import codex_transcript_normalizer as codex
from app.services import transcript_cache
from app.services.transcript_cache import IncrementalTranscriptCache, StatCache

MODULES = [claude, codex]
IDS = ["claude", "codex"]


def claude_line(n: int, role: str = "user", text: str | None = None) -> str:
    return json.dumps(
        {
            "type": role,
            "uuid": f"u{n}",
            "timestamp": f"2026-01-01T00:00:{n % 60:02d}Z",
            "message": {"role": role, "content": text if text is not None else f"msg {n}"},
        }
    )


def claude_tool(n: int, name: str = "Bash", tool_id: str | None = None) -> str:
    return json.dumps(
        {
            "type": "assistant",
            "uuid": f"t{n}",
            "timestamp": "2026-01-01T00:00:00Z",
            "message": {
                "role": "assistant",
                "content": [{"type": "tool_use", "id": tool_id or f"id{n}", "name": name, "input": {}}],
            },
        }
    )


def claude_result(n: int, tool_id: str, text: str) -> str:
    return json.dumps(
        {
            "type": "user",
            "uuid": f"r{n}",
            "timestamp": "2026-01-01T00:00:01Z",
            "message": {
                "role": "user",
                "content": [{"type": "tool_result", "tool_use_id": tool_id, "content": text}],
            },
        }
    )


def codex_line(n: int, role: str = "assistant", text: str | None = None) -> str:
    return json.dumps(
        {
            "type": "response_item",
            "timestamp": "2026-01-01T00:00:00+00:00",
            "payload": {
                "type": "message",
                "role": role,
                "content": [
                    {"type": "output_text" if role == "assistant" else "input_text",
                     "text": text if text is not None else f"msg {n}"}
                ],
            },
        }
    )


def make_line(module, n: int, text: str | None = None) -> str:
    if module is claude:
        return claude_line(n, "assistant" if n % 2 else "user", text)
    return codex_line(n, "assistant" if n % 2 else "user", text)


def check(cache: IncrementalTranscriptCache, module, path: Path) -> dict:
    expected = module.normalize_transcript(path)
    actual = cache.normalize(path)
    assert actual == expected
    return actual


def append(path: Path, data: str | bytes) -> None:
    with path.open("ab") as handle:
        handle.write(data.encode() if isinstance(data, str) else data)


def bump_mtime(path: Path, seconds: int = 5) -> None:
    stat = path.stat()
    os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns + seconds * 1_000_000_000))


@pytest.fixture(params=MODULES, ids=IDS)
def module(request):
    return request.param


def test_empty_file_and_appends(tmp_path, module) -> None:
    path = tmp_path / "t.jsonl"
    path.write_bytes(b"")
    cache = IncrementalTranscriptCache(module)
    assert check(cache, module, path)["messages"] == []
    for n in range(5):
        append(path, make_line(module, n) + "\n")
        check(cache, module, path)
    assert len(check(cache, module, path)["messages"]) == 5


def test_partial_last_line_then_completed(tmp_path, module) -> None:
    path = tmp_path / "t.jsonl"
    line = make_line(module, 1)
    path.write_text(make_line(module, 0) + "\n" + line[:20])
    cache = IncrementalTranscriptCache(module)
    check(cache, module, path)
    append(path, line[20:40])
    check(cache, module, path)
    append(path, line[40:])
    check(cache, module, path)
    append(path, "\n")
    result = check(cache, module, path)
    assert len(result["messages"]) == 2
    # Riga finale completa ma senza \n: viene inclusa come oggi.
    append(path, make_line(module, 2))
    assert len(check(cache, module, path)["messages"]) == 3


def test_rewrite_in_place_same_size_other_mtime(tmp_path, module) -> None:
    path = tmp_path / "t.jsonl"
    path.write_text(make_line(module, 1, "aaaa") + "\n")
    cache = IncrementalTranscriptCache(module)
    check(cache, module, path)
    path.write_text(make_line(module, 1, "bbbb") + "\n")
    bump_mtime(path)
    result = check(cache, module, path)
    assert result["messages"][0]["content"] == "bbbb"


def test_truncation_and_new_inode(tmp_path, module) -> None:
    path = tmp_path / "t.jsonl"
    path.write_text("".join(make_line(module, n) + "\n" for n in range(6)))
    cache = IncrementalTranscriptCache(module)
    check(cache, module, path)
    path.write_text(make_line(module, 9) + "\n")
    assert len(check(cache, module, path)["messages"]) == 1
    other = tmp_path / "other.jsonl"
    other.write_text("".join(make_line(module, n) + "\n" for n in range(10, 20)))
    os.replace(other, path)
    assert len(check(cache, module, path)["messages"]) == 10


def test_window_slides_while_appending(tmp_path, module, monkeypatch) -> None:
    monkeypatch.setattr(claude, "MAX_SOURCE_BYTES", 4096)
    path = tmp_path / "t.jsonl"
    path.write_text("")
    cache = IncrementalTranscriptCache(module)
    for n in range(80):
        append(path, make_line(module, n, "x" * (n % 7 * 11)) + "\n")
        if n % 3 == 0:
            append(path, make_line(module, n)[:15])  # parziale poi sovrascritto sotto
            check(cache, module, path)
            data = path.read_bytes()
            path.write_bytes(data[:-15])
            bump_mtime(path, n + 1)
        check(cache, module, path)
    assert check(cache, module, path)["truncated"] is True


def test_line_starting_exactly_at_window_start(tmp_path, module, monkeypatch) -> None:
    window = 600
    monkeypatch.setattr(claude, "MAX_SOURCE_BYTES", window)
    first = (make_line(module, 1, "a" * 20) + "\n").encode()
    second = (make_line(module, 2, "b" * 20) + "\n").encode()
    third = (make_line(module, 3, "c" * 20) + "\n").encode()
    head = len(first)
    # Ultima riga di lunghezza tale che la seconda riga inizi esattamente a start.
    for width in range(400):
        last = (make_line(module, 5, "p" * width) + "\n").encode()
        if head + len(second) + len(third) + len(last) == head + window:
            break
    else:
        pytest.fail("larghezza non raggiungibile")
    path = tmp_path / "t.jsonl"
    path.write_bytes(first + second + third + last)
    assert path.stat().st_size - window == head
    cache = IncrementalTranscriptCache(module)
    result = check(cache, module, path)
    assert result["truncated"] is True
    # La riga che inizia a start e' tagliata come da read_tail.
    assert all(m["content"] != "a" * 20 for m in result["messages"])
    assert len(result["messages"]) == 2
    # Un append successivo fa scorrere la finestra oltre la seconda riga.
    append(path, (make_line(module, 6, "q" * 10) + "\n").encode())
    check(cache, module, path)


def test_cr_separators_and_invalid_utf8(tmp_path, module) -> None:
    path = tmp_path / "t.jsonl"
    cache = IncrementalTranscriptCache(module)
    path.write_bytes(b"")
    check(cache, module, path)
    chunks = [
        make_line(module, 1).encode() + b"\r\n",
        make_line(module, 2).encode() + b"\r" + make_line(module, 3).encode() + b"\n",
        # JSON con separatore Unicode e \x85 grezzi: oggi spezzato e scartato.
        make_line(module, 4, "a b").replace("\\u2028", " ").encode() + b"\n",
        make_line(module, 5, "a\x85b").replace("\\u0085", "\x85").encode() + b"\n",
        b"\xff\xfe" + make_line(module, 6).encode() + b"\xc3\n",
        make_line(module, 7).encode() + b"\x0b" + make_line(module, 8).encode() + b"\x0c\x1c\n",
        b"\n\n",
        make_line(module, 9).encode(),
    ]
    for chunk in chunks:
        append(path, chunk)
        check(cache, module, path)


def test_ask_user_question_result_in_later_append(tmp_path) -> None:
    path = tmp_path / "t.jsonl"
    cache = IncrementalTranscriptCache(claude)
    ask = json.dumps(
        {
            "type": "assistant",
            "uuid": "q1",
            "timestamp": "2026-01-01T00:00:00Z",
            "message": {
                "role": "assistant",
                "content": [
                    {
                        "type": "tool_use",
                        "id": "toolu_ask",
                        "name": "AskUserQuestion",
                        "input": {"questions": [{"question": "Quale?", "header": "H",
                                                  "options": [{"label": "A"}, {"label": "B"}]}]},
                    }
                ],
            },
        }
    )
    path.write_text(claude_line(1) + "\n" + ask + "\n")
    before = check(cache, claude, path)
    assert [m["role"] for m in before["messages"]] == ["user", "assistant"]
    append(path, claude_result(1, "toolu_ask", "risposta A") + "\n")
    after = check(cache, claude, path)
    assert after["messages"][-1]["content"] == "risposta A"
    # Un tool_result di un altro tool resta escluso, anche dopo altri append.
    append(path, claude_result(2, "toolu_other", "segreto") + "\n")
    after = check(cache, claude, path)
    assert all(m["content"] != "segreto" for m in after["messages"])
    # Il risultato arriva prima della domanda nella finestra: nessun legame.
    path.write_text(claude_result(3, "toolu_late", "orfano") + "\n")
    check(cache, claude, path)
    append(path, claude_tool(9, "AskUserQuestion", "toolu_late") + "\n")
    check(cache, claude, path)


def test_pending_activity_resolves_on_append(tmp_path) -> None:
    path = tmp_path / "t.jsonl"
    cache = IncrementalTranscriptCache(claude)
    path.write_text(claude_line(1) + "\n" + claude_tool(2) + "\n")
    first = check(cache, claude, path)
    assert first["messages"][-1]["pending"] is True
    # Il risultato della cache non deve conservare il flag pending nello stato.
    append(path, claude_line(3, "assistant", "fatto") + "\n")
    second = check(cache, claude, path)
    assert [m["pending"] for m in second["messages"]] == [False, False, False]
    append(path, claude_tool(4) + "\n")
    third = check(cache, claude, path)
    assert third["messages"][-1]["pending"] is True
    assert third["messages"][-2]["pending"] is False


def test_max_messages_and_long_content(tmp_path, module, monkeypatch) -> None:
    monkeypatch.setattr(claude, "MAX_MESSAGES", 5)
    monkeypatch.setattr(claude, "MAX_MESSAGE_CHARS", 30)
    monkeypatch.setattr(codex, "MAX_MESSAGES", 5)
    monkeypatch.setattr(codex, "MAX_MESSAGE_CHARS", 30)
    path = tmp_path / "t.jsonl"
    path.write_text("")
    cache = IncrementalTranscriptCache(module)
    for n in range(9):
        append(path, make_line(module, n) + "\n")
        result = check(cache, module, path)
    assert len(result["messages"]) == 5 and result["truncated"] is True
    path.write_text(make_line(module, 1, "z" * 100) + "\n")
    bump_mtime(path)
    result = check(cache, module, path)
    assert result["truncated"] is True and len(result["messages"][0]["content"]) == 30


def test_random_append_sequences_match(tmp_path, module, monkeypatch) -> None:
    monkeypatch.setattr(claude, "MAX_SOURCE_BYTES", 3000)
    rng = random.Random(7)
    path = tmp_path / "t.jsonl"
    path.write_text("")
    cache = IncrementalTranscriptCache(module)
    for n in range(1, 121):
        kind = rng.random()
        if module is claude and kind < 0.2:
            chunk = claude_tool(n)
        elif module is claude and kind < 0.3:
            chunk = claude_tool(n, "AskUserQuestion", f"a{n}")
        elif module is claude and kind < 0.4:
            chunk = claude_result(n, f"a{n - 1}", f"ans {n}")
        else:
            chunk = make_line(module, n, "w" * rng.randrange(0, 200))
        data = chunk + ("\n" if rng.random() < 0.8 else "")
        if not data.endswith("\n"):
            data += "\n"
        cut = rng.randrange(1, len(data))
        append(path, data[:cut])
        check(cache, module, path)
        append(path, data[cut:])
        check(cache, module, path)


def test_already_parsed_lines_are_not_reparsed(tmp_path, module, monkeypatch) -> None:
    calls: list[str] = []
    original = module.parse_line

    def counting(text: str):
        calls.append(text)
        return original(text)

    monkeypatch.setattr(module, "parse_line", counting)
    path = tmp_path / "t.jsonl"
    path.write_text("".join(make_line(module, n) + "\n" for n in range(10)))
    cache = IncrementalTranscriptCache(module)
    cache.normalize(path)
    assert len(calls) == 10
    cache.normalize(path)  # invariato
    assert len(calls) == 10
    append(path, make_line(module, 10) + "\n")
    cache.normalize(path)
    assert len(calls) == 11
    tail = make_line(module, 11)
    append(path, tail)  # senza \n: analizzata a ogni chiamata, mai in cache
    cache.normalize(path)
    cache.normalize(path)
    assert len(calls) == 13
    append(path, "\n")
    cache.normalize(path)
    cache.normalize(path)
    assert len(calls) == 14


def test_result_mutation_does_not_affect_next_call(tmp_path, module) -> None:
    path = tmp_path / "t.jsonl"
    lines = [make_line(module, n) for n in range(4)]
    if module is claude:
        lines.append(claude_tool(9))
    path.write_text("".join(line + "\n" for line in lines))
    cache = IncrementalTranscriptCache(module)
    first = cache.normalize(path)
    expected = module.normalize_transcript(path)
    first["messages"].pop(0)
    first["truncated"] = True
    first["messages"][0]["content"] = "alterato"
    first["messages"][-1]["pending"] = "x"
    second = cache.normalize(path)
    assert second == expected
    assert second is not first and second["messages"] is not first["messages"]


def test_missing_file_propagates_and_is_not_cached(tmp_path, module) -> None:
    cache = IncrementalTranscriptCache(module)
    path = tmp_path / "manca.jsonl"
    with pytest.raises(FileNotFoundError):
        cache.normalize(path)
    path.write_text(make_line(module, 1) + "\n")
    assert check(cache, module, path)["messages"]
    path.unlink()
    with pytest.raises(FileNotFoundError):
        cache.normalize(path)


def test_lru_eviction_by_entries_and_chars(tmp_path) -> None:
    paths = []
    for index in range(3):
        path = tmp_path / f"t{index}.jsonl"
        path.write_text(claude_line(index, text="c" * 100) + "\n")
        paths.append(path)
    cache = IncrementalTranscriptCache(claude, max_entries=2)
    for path in paths:
        check(cache, claude, path)
    assert list(cache._states) == paths[1:]
    check(cache, claude, paths[1])
    check(cache, claude, paths[0])
    assert list(cache._states) == [paths[1], paths[0]]
    small = IncrementalTranscriptCache(claude, max_cached_chars=250)
    for path in paths:
        check(small, claude, path)
    assert len(small._states) == 2
    tiny = IncrementalTranscriptCache(claude, max_cached_chars=10)
    check(tiny, claude, paths[0])
    assert not tiny._states


def test_stat_cache_hit_miss_and_lru(tmp_path) -> None:
    calls: list[Path] = []

    def loader(path: Path) -> str:
        calls.append(path)
        return path.read_text()

    cache: StatCache[str] = StatCache(loader, max_entries=2)
    a = tmp_path / "a.json"
    a.write_text("uno")
    assert cache.get(a) == "uno" and cache.get(a) == "uno"
    assert len(calls) == 1
    a.write_text("due!")  # size diversa
    assert cache.get(a) == "due!"
    a.write_text("tre!")  # stessa size
    bump_mtime(a)
    assert cache.get(a) == "tre!"
    assert len(calls) == 3
    b = tmp_path / "b.json"
    b.write_text("tre!")
    os.replace(b, a)  # nuovo inode, stessa size
    bump_mtime(a, 0)
    assert cache.get(a) == "tre!"
    assert len(calls) == 4
    # LRU: a, b, c con capienza 2 -> a viene espulso.
    b.write_text("b")
    c = tmp_path / "c.json"
    c.write_text("c")
    cache.get(b)
    cache.get(c)
    n = len(calls)
    cache.get(b)
    cache.get(c)
    assert len(calls) == n
    cache.get(a)
    assert len(calls) == n + 1


def test_stat_cache_exceptions_not_stored(tmp_path) -> None:
    state = {"fail": True}

    def loader(path: Path) -> str:
        if state["fail"]:
            raise ValueError("boom")
        return "ok"

    cache: StatCache[str] = StatCache(loader)
    path = tmp_path / "x.json"
    path.write_text("{}")
    with pytest.raises(ValueError):
        cache.get(path)
    state["fail"] = False
    assert cache.get(path) == "ok"
    with pytest.raises(FileNotFoundError):
        cache.get(tmp_path / "nope.json")


def test_module_exports() -> None:
    assert transcript_cache.IncrementalTranscriptCache is IncrementalTranscriptCache
