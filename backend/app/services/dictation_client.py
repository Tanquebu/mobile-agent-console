"""Audio effimero verso il worker locale, mai verso provider agentici."""

import asyncio
import json
from collections.abc import AsyncIterator
from contextlib import aclosing, suppress

MAX_AUDIO_BYTES = 10 * 1024 * 1024
MAX_RESPONSE_BYTES = 128 * 1024
AUDIO_TYPES = {"audio/webm", "audio/ogg", "audio/opus", "audio/mp4", "audio/wav"}


class DictationError(Exception):
    def __init__(self, status: int, message: str):
        self.status = status
        super().__init__(message)


class DictationClient:
    def __init__(self, socket_file: str, timeout: float = 120):
        self.socket_file = socket_file
        self.timeout = timeout

    async def transcribe(self, audio: bytes, language: str) -> str:
        async with aclosing(self.events(audio, language, progress=False)) as events:
            async for result in events:
                if "text" in result:
                    return result["text"]
        raise DictationError(503, "Trascrizione incompleta.")

    async def events(self, audio: bytes, language: str, *, progress: bool = True) -> AsyncIterator[dict]:
        writer = None
        try:
            async with asyncio.timeout(self.timeout):
                reader, writer = await asyncio.open_unix_connection(self.socket_file)
                header = {"size": len(audio), "language": language}
                if progress:
                    header["progress"] = True
                writer.write(json.dumps(header).encode() + b"\n")
                writer.write(audio)
                await writer.drain()
                for _ in range(128):
                    payload = await reader.readexactly(4)
                    size = int.from_bytes(payload, "big")
                    if not 0 < size <= MAX_RESPONSE_BYTES:
                        raise ValueError("response size")
                    result = json.loads(await reader.readexactly(size))
                    if not isinstance(result, dict):
                        raise TypeError("response type")
                    if "phase" in result:
                        if result["phase"] not in ("preparing", "transcribing"):
                            raise ValueError("invalid phase")
                        percent = result.get("percent")
                        if percent is not None and (type(percent) is not int or not 0 <= percent <= 100):
                            raise ValueError("invalid progress")
                        yield {"phase": result["phase"], "percent": percent}
                        continue
                    errors = {
                        "busy": (409, "Un'altra trascrizione è in corso. Riprova tra poco."),
                        "invalid_audio": (422, "Audio non valido o più lungo di 60 secondi."),
                        "no_speech": (422, "Nessuna voce riconosciuta. Prova a registrare di nuovo."),
                        "timeout": (504, "La trascrizione ha impiegato troppo tempo. Riprova con un audio più breve."),
                        "unavailable": (503, "Il servizio di dettatura non è disponibile."),
                    }
                    if result.get("error") in errors:
                        raise DictationError(*errors[result["error"]])
                    text = result.get("text")
                    if not isinstance(text, str) or not text.strip() or len(text) > 65536:
                        raise ValueError("invalid transcript")
                    yield {"text": text.strip()}
                    return
                raise ValueError("too many events")
        except TimeoutError as exc:
            raise DictationError(504, "La trascrizione ha impiegato troppo tempo.") from exc
        except (OSError, ValueError, TypeError, asyncio.IncompleteReadError) as exc:
            raise DictationError(503, "Il servizio di dettatura non è disponibile.") from exc
        finally:
            if writer is not None:
                writer.close()
                with suppress(OSError):
                    await writer.wait_closed()
