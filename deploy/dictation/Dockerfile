FROM python:3.14-slim AS build
RUN apt-get update && apt-get install -y --no-install-recommends cmake g++ make curl ca-certificates \
    && rm -rf /var/lib/apt/lists/*
ARG WHISPER_VERSION=v1.9.5
WORKDIR /src
RUN curl -fsSL --retry 3 "https://github.com/ggml-org/whisper.cpp/archive/refs/tags/${WHISPER_VERSION}.tar.gz" \
    | tar xz --strip-components=1 \
    && cmake -S . -B build -DCMAKE_BUILD_TYPE=Release -DBUILD_SHARED_LIBS=OFF \
       -DGGML_NATIVE=OFF -DWHISPER_BUILD_TESTS=OFF \
    && cmake --build build --target whisper-cli -j2

FROM python:3.14-slim
RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg libgomp1 \
    && rm -rf /var/lib/apt/lists/* \
    && mkdir /dictation && chown 10001:10001 /dictation && chmod 750 /dictation
COPY --from=build /src/build/bin/whisper-cli /usr/local/bin/whisper-cli
COPY --from=build /src/LICENSE /usr/share/doc/whisper-cpp/LICENSE
COPY --chmod=644 worker.py /app/worker.py
RUN chmod 755 /app && chmod 644 /app/worker.py
USER 10001:10001
ENV PYTHONDONTWRITEBYTECODE=1
CMD ["python", "/app/worker.py"]
