FROM golang:1.26 AS zlib
RUN CGO_ENABLED=0 go install github.com/heartleo/zlib/cmd/zlib@v0.0.17

FROM python:3.12-slim
WORKDIR /app
COPY --from=zlib /go/bin/zlib /usr/local/bin/zlib
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY ebook_mcp ./ebook_mcp
EXPOSE 8001
HEALTHCHECK --interval=30s --timeout=5s \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://localhost:8001/health')" || exit 1
CMD ["python", "-m", "ebook_mcp"]
