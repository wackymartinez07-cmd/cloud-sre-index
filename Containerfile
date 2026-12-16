ARG BASE
FROM ${BASE}
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PYTHONPATH=/opt/deps:/opt/lab:/opt/project PYTEST_ADDOPTS=-pno:cacheprovider
COPY tofu /usr/local/bin/tofu
COPY --chown=10001:10001 mirror /mirror
COPY deps /opt/deps
COPY runner /opt/lab
COPY project /opt/project
RUN chmod 755 /opt/lab/run /usr/local/bin/tofu && mkdir /work && chown 10001:10001 /work
WORKDIR /opt/project
USER 10001:10001
ENTRYPOINT ["/opt/lab/run"]
CMD ["serve"]
