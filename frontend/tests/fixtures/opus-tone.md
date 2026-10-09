# Fixture audio Opus

Tono sintetico di 440 Hz, mono, un secondo. Nessuna registrazione personale.
Generato per verificare caricamento, firma Ogg Opus, richieste Range e playback:

```sh
ffmpeg -f lavfi -i 'sine=frequency=440:duration=1' -c:a libopus -b:a 16k -ac 1 opus-tone.opus
```
