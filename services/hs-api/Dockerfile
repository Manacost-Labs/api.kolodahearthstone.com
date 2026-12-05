FROM golang:1.27-alpine AS builder

WORKDIR /src
COPY go.mod go.sum ./
RUN go mod download

COPY . .
ARG BUILD_ID=prod
ARG GIT_COMMIT=unknown
ARG BUILT_AT=unknown

RUN CGO_ENABLED=0 GOOS=linux GOARCH=amd64 go build \
    -trimpath \
    -ldflags="-s -w -X github.com/manacost-labs/hs-data-api/services/hs-api/internal/buildinfo.BuildID=${BUILD_ID} -X github.com/manacost-labs/hs-data-api/services/hs-api/internal/buildinfo.GitCommit=${GIT_COMMIT} -X github.com/manacost-labs/hs-data-api/services/hs-api/internal/buildinfo.BuiltAt=${BUILT_AT}" \
    -o /out/hs-api ./cmd/hs-api

FROM alpine:3.21

RUN apk add --no-cache ca-certificates tzdata curl \
    && adduser -D -u 10001 hsapi

WORKDIR /app
COPY --from=builder /out/hs-api /app/hs-api
COPY --from=builder /src/migrations /app/migrations

USER hsapi
EXPOSE 8080
HEALTHCHECK --interval=15s --timeout=3s --start-period=5s --retries=3 \
    CMD curl -fsS http://127.0.0.1:8080/up >/dev/null || exit 1

ENTRYPOINT ["/app/hs-api"]
CMD ["serve", "--addr", "0.0.0.0:8080", "--backend", "clickhouse"]
