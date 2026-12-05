GO ?= go
BUILD_ID ?= $(shell date -u +%Y%m%dT%H%M%SZ)-$(shell git rev-parse --short HEAD 2>/dev/null || echo local)
GIT_COMMIT ?= $(shell git rev-parse HEAD 2>/dev/null || echo unknown)
BUILT_AT ?= $(shell date -u +%Y-%m-%dT%H:%M:%SZ)
LDFLAGS := -X github.com/manacost-labs/hs-data-api/services/hs-api/internal/buildinfo.BuildID=$(BUILD_ID) \
           -X github.com/manacost-labs/hs-data-api/services/hs-api/internal/buildinfo.GitCommit=$(GIT_COMMIT) \
           -X github.com/manacost-labs/hs-data-api/services/hs-api/internal/buildinfo.BuiltAt=$(BUILT_AT)

.PHONY: build test test-race vet version-info

build:
	$(GO) build -ldflags "$(LDFLAGS)" -o bin/hs-api ./cmd/hs-api

test:
	$(GO) test -v ./...

test-race:
	$(GO) test -race -v ./...

vet:
	$(GO) vet ./...

version-info: build
	./bin/hs-api version
	$(GO) version -m bin/hs-api | head -n 30
