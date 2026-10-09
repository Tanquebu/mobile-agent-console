#!/bin/sh
# Da eseguire dalla directory stabile del repository.
set -eu
model_dir="${MAC_DICTATION_MODEL_DIR:-.models/dictation}"
model_file="$model_dir/ggml-base-q5_1.bin"
expected=422f1ae452ade6f30a004d7e5c6a43195e4433bc370bf23fac9cc591f01a8898
mkdir -p "$model_dir"
model_temp=$(mktemp "$model_dir/.download-XXXXXX")
trap 'rm -f "$model_temp"' EXIT HUP INT TERM
curl -fL --retry 3 --max-time 300 \
  https://huggingface.co/ggerganov/whisper.cpp/resolve/5359861c739e955e79d9a303bcbc70fb988958b1/ggml-base-q5_1.bin \
  -o "$model_temp"
printf '%s  %s\n' "$expected" "$model_temp" | sha256sum -c -
chmod 644 "$model_temp"
chmod 755 "$model_dir"
mv "$model_temp" "$model_file"
