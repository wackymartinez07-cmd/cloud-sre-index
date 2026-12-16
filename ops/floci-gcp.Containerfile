ARG BASE
ARG BUILDER
FROM ${BUILDER} AS mandrel
RUN cp -L /usr/lib64/libz.so.1 /tmp/libz.so.1

FROM ${BASE}
ARG VERSION
LABEL org.opencontainers.image.title="Floci GCP with local KMS decrypt fix" \
      org.opencontainers.image.version="${VERSION}"
ENV FLOCI_GCP_VERSION=${VERSION}
# The Mandrel build links zlib dynamically. The stock runtime lacks it.
COPY --from=mandrel /tmp/libz.so.1 /usr/lib64/libz.so.1
COPY --chown=1001:0 --chmod=755 application /app/application
COPY LICENSE /app/LICENSE
RUN libs=$(LD_TRACE_LOADED_OBJECTS=1 /app/application) && \
    case "$libs" in *"not found"*) echo "$libs" >&2; exit 1;; esac
