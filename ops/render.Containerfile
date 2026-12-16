ARG BASE
FROM ${BASE}
ARG PACKAGES
RUN apt-get update -qq && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends ${PACKAGES} && rm -rf /var/lib/apt/lists/*
COPY archify /opt/archify
ENV ARCHIFY_CHROME=/usr/bin/chromium ARCHIFY_UPDATE_CHECK_DISABLED=1 HOME=/tmp/render
WORKDIR /stage
USER 10001:10001
