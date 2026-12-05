# syntax=docker/dockerfile:1

# --- Windows client (cross-compiled, tested) ---------------------------------
# runs natively on the build machine; the result is a Windows exe for every server platform
FROM --platform=$BUILDPLATFORM golang:1.27.4 AS client
ARG CLIENT_ARCH=amd64
WORKDIR /src
COPY client/go.mod client/go.sum ./
RUN go mod download
COPY client/*.go ./
RUN go test ./... \
 && GOOS=windows GOARCH=${CLIENT_ARCH} CGO_ENABLED=0 \
    go build -trimpath -ldflags "-H=windowsgui -s -w" -o /out/medienzeit.exe .
COPY client/package/ /out/

# --- Server ------------------------------------------------------------------
FROM python:3.13-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app
COPY server/requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY server/app ./app
COPY --from=client /out ./client
RUN useradd --system --uid 10001 --no-create-home medienzeit \
 && mkdir /data && chown medienzeit /data
USER medienzeit
VOLUME /data
EXPOSE 8000
HEALTHCHECK --interval=60s --timeout=5s --start-period=20s --retries=3 \
  CMD ["python", "-c", "import urllib.request,sys; sys.exit(urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=4).status != 200)"]
# exactly one worker: the FritzBox collector runs inside the app; no access log (OIDC codes in URLs)
CMD ["uvicorn", "app.main:create_app", "--factory", "--host", "0.0.0.0", "--port", "8000", "--workers", "1", "--no-access-log"]
