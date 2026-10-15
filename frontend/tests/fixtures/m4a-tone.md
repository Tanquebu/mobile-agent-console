# Fixture audio M4A

Tono sintetico di 440 Hz, mono, un secondo. Nessuna registrazione personale.
Due varianti: brand `M4A ` come i Memo vocali iOS, brand `mp42` come molti
registratori Android.

```sh
ffmpeg -f lavfi -i 'sine=frequency=440:duration=1' -c:a aac -b:a 32k -ac 1 -f ipod m4a-tone.m4a
ffmpeg -f lavfi -i 'sine=frequency=440:duration=1' -c:a aac -b:a 32k -ac 1 -f mp4 -brand mp42 m4a-tone-android.m4a
```
