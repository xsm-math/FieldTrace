FROM fieldtrace-cache/golang:4446251c4078 AS go
WORKDIR /src
ENV GOPROXY=file:///goproxy GOTOOLCHAIN=local CGO_ENABLED=0 GOMAXPROCS=2 GOWORK=off
COPY .data/goproxy/ /goproxy/
COPY runtime/go.mod runtime/go.sum ./
RUN go mod download && go mod verify
COPY runtime/ .
ARG PROFILE=release
RUN set -eu; case "$PROFILE" in release) tags="" ;; lab) tags=fieldtrace_lab ;; *) exit 2 ;; esac; \
    FT_LAB=1 go test -mod=readonly -buildvcs=false -count=1 -tags="$tags" ./... && \
    go build -tags="$tags" -mod=readonly -buildvcs=false -trimpath -ldflags="-s -w" -o /ft38 .

FROM fieldtrace-cache/python:2257b5221f82 AS deps
COPY requirements-linux.lock /deps/
COPY .data/wheels/ /deps/wheels/
RUN python -m pip install --disable-pip-version-check --no-cache-dir --no-compile \
 --no-index --find-links=/deps/wheels --only-binary=:all: --require-hashes -r /deps/requirements-linux.lock && python -m pip check

FROM fieldtrace-cache/python:2257b5221f82 AS projection
WORKDIR /project
COPY app/ ./
COPY hydrate.py ./
# The three original ZIPs exist only in a read-only BuildKit mount.
RUN --mount=type=bind,source=.data/blind12,target=/project/.data/blind12 python -B hydrate.py

FROM fieldtrace-cache/python:2257b5221f82
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PYTHONUTF8=1 PYTHONHASHSEED=0 HOME=/tmp \
 FIELDTRACE_PLANNER=v19 FIELDTRACE_BACKEND=cpu LANGCHAIN_TRACING=false LANGCHAIN_TRACING_V2=false LANGSMITH_TRACING=false
WORKDIR /opt/fieldtrace
COPY --from=deps /usr/local/lib/python3.14/site-packages/ /usr/local/lib/python3.14/site-packages/
RUN mkdir /traces && chown 10001:10001 /traces
# A private checkout can have file modes 0600 and directories 0700.
# The non-root runtime must work without relaxing permissions on the host.
COPY --chown=10001:10001 app/ ./
COPY --chown=10001:10001 .data/c9-tok/ .data/c9-tok/
COPY --from=projection --chown=10001:10001 /project/reports/flow14/ reports/flow14/
COPY --chown=10001:10001 LICENSE NOTICE NOTICE.md DATA.json DATA_PROVENANCE.md ./
COPY --chown=10001:10001 third_party/ third_party/
USER 10001:10001
RUN python -B -c "import durable.entry,agent16.mcpserver;from agent16.prepared import prepared;from agent16.tools import _lines;from agent16.engine import tokenizer;tokenizer();[(_lines(k),prepared(k)) for k in ('night','coze','lake')]"
RUN python -B -m unittest discover -v -s tests
COPY --from=go /ft38 /usr/local/bin/ft38
CMD ["ft38","worker"]
