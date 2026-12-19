FROM python:3.12-slim
WORKDIR /app

# The official heartleo/zlib release, pinned and checksum-verified.
ARG TARGETARCH
RUN set -eu; \
    case "${TARGETARCH:-amd64}" in \
      amd64) arch=x86_64; sum=c2c18eca191bedef7af965f1cb268b00960e595c2d43814813e2798c28bcb5f9 ;; \
      arm64) arch=arm64; sum=59b9bf33dd4adfc92f5cebd359ebe40b509bb33cd03c6a29c6a10b0960778af1 ;; \
      *) echo "unsupported architecture" >&2; exit 1 ;; \
    esac; \
    python -c "import sys, urllib.request; urllib.request.urlretrieve(sys.argv[1], '/tmp/zlib.tar.gz')" \
      "https://github.com/heartleo/zlib/releases/download/v0.0.17/zlib_0.0.17_linux_$arch.tar.gz"; \
    echo "$sum  /tmp/zlib.tar.gz" | sha256sum -c -; \
    tar -xzf /tmp/zlib.tar.gz -C /usr/local/bin zlib; \
    rm /tmp/zlib.tar.gz; \
    zlib --version

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY ebook_mcp ./ebook_mcp
EXPOSE 8001
HEALTHCHECK --interval=30s --timeout=5s \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://localhost:8001/health')" || exit 1
CMD ["python", "-m", "ebook_mcp"]
