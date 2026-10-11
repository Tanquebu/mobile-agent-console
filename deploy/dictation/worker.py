"""Worker Whisper locale: socket Unix, una richiesta, nessun dato persistente."""
import array
import asyncio
import json
import os
import re
import wave
from contextlib import suppress
from pathlib import Path
from tempfile import TemporaryDirectory

MAX_BYTES = 10 * 1024 * 1024
MAX_SECONDS = 61  # un secondo di tolleranza per il timer/encoder del browser
SOCKET = os.environ.get("DICTATION_SOCKET", "/dictation/whisper.sock")
MODEL = os.environ.get("DICTATION_MODEL", "/models/ggml-base-q5_1.bin")


class AudioError(Exception):
    pass


async def run(*args: str, timeout: float, progress=None):
    process = await asyncio.create_subprocess_exec(
        *args, stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.PIPE if progress else asyncio.subprocess.DEVNULL,
    )
    try:
        async with asyncio.timeout(timeout):
            if progress:
                previous = -1
                while line := await process.stderr.readline():
                    # Solo la percentuale tipizzata attraversa il boundary; mai log grezzi.
                    match = re.fullmatch(rb"whisper_print_progress_callback: progress =\s*(\d{1,3})%\s*", line)
                    if match and previous < int(match[1]) <= 100:
                        previous = int(match[1])
                        await progress({"phase": "transcribing", "percent": previous})
            if await process.wait() != 0:
                raise AudioError()
    finally:
        if process.returncode is None:
            with suppress(ProcessLookupError):
                process.kill()
            await process.wait()


async def transcribe(audio: bytes, language: str, progress=None) -> dict:
    if progress:
        await progress({"phase": "preparing"})
    if not Path(MODEL).is_file():
        return {"error": "unavailable"}
    # Tutti i file sono in tmpfs privato; anche errori/cancellazioni eliminano tutto.
    with TemporaryDirectory(prefix="dictation-") as directory:
        source = Path(directory) / "input"
        pcm = Path(directory) / "audio.wav"
        output = Path(directory) / "transcript"
        source.write_bytes(audio)
        try:
            await run(
                "ffmpeg", "-nostdin", "-v", "error", "-protocol_whitelist", "file,pipe",
                "-i", str(source), "-t", str(MAX_SECONDS + 1), "-map", "0:a:0", "-vn",
                "-ar", "16000", "-ac", "1", "-c:a", "pcm_s16le", str(pcm), timeout=15,
            )
            with wave.open(str(pcm), "rb") as wav:
                if not 0 < wav.getnframes() <= MAX_SECONDS * 16000:
                    return {"error": "invalid_audio"}
                samples = array.array("h", wav.readframes(wav.getnframes()))
            # Evita allucinazioni su silenzio, senza invocare il modello.
            if sum(sample * sample for sample in samples) / len(samples) < 80**2:
                return {"error": "no_speech"}
        except (AudioError, wave.Error, EOFError):
            return {"error": "invalid_audio"}
        try:
            if progress:
                await progress({"phase": "transcribing"})
            await run(
                "whisper-cli", "-m", MODEL, "-f", str(pcm), "-l", language,
                "-t", "2", "--no-gpu", "-otxt", "-of", str(output),
                "-nt", "-np", "-sns", "-pp", timeout=90, progress=progress,
            )
        except AudioError:
            return {"error": "unavailable"}
        transcript = output.with_suffix(".txt")
        if not transcript.is_file() or transcript.stat().st_size > 65536:
            return {"error": "unavailable"}
        text = transcript.read_text().strip()
        return {"text": text} if text else {"error": "no_speech"}


async def serve(reader: asyncio.StreamReader, writer: asyncio.StreamWriter, lock: asyncio.Lock):
    async def reply(result):
        payload = json.dumps(result, ensure_ascii=False).encode()
        writer.write(len(payload).to_bytes(4, "big") + payload)
        await writer.drain()

    try:
        if lock.locked():
            await reply({"error": "busy"})
            return
        async with lock:
            async with asyncio.timeout(20):
                header = json.loads(await reader.readline())
                if not isinstance(header, dict):
                    raise ValueError()
                size, language = header.get("size"), header.get("language")
                if type(size) is not int or not 0 < size <= MAX_BYTES or language not in ("it", "en", "auto"):
                    raise ValueError()
                audio = await reader.readexactly(size)
            task = asyncio.create_task(
                transcribe(audio, language, reply) if header.get("progress") is True
                else transcribe(audio, language)
            )
            disconnected = asyncio.create_task(reader.read(1))
            try:
                done, _ = await asyncio.wait((task, disconnected), return_when=asyncio.FIRST_COMPLETED)
                if task in done:
                    await reply(task.result())
            finally:
                for pending in (task, disconnected):
                    pending.cancel()
                await asyncio.gather(task, disconnected, return_exceptions=True)
    except TimeoutError:
        with suppress(OSError):
            await reply({"error": "timeout"})
    except (ValueError, asyncio.IncompleteReadError):
        with suppress(OSError):
            await reply({"error": "invalid_audio"})
    except OSError:
        with suppress(OSError):
            await reply({"error": "unavailable"})
    finally:
        writer.close()
        with suppress(OSError):
            await writer.wait_closed()


async def main():
    os.umask(0o077)
    path = Path(SOCKET)
    path.unlink(missing_ok=True)
    lock = asyncio.Lock()
    server = await asyncio.start_unix_server(lambda r, w: serve(r, w, lock), path=path, limit=1024, backlog=4)
    path.chmod(0o660)
    async with server:
        await server.serve_forever()


if __name__ == "__main__":
    asyncio.run(main())
