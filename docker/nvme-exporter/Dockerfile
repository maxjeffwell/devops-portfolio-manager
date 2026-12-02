# nvme_exporter v3.0.0 (github.com/E4-Computer-Engineering/nvme-exporter) + nvme-cli.
# Upstream publishes binaries but no container image, and its sample manifest still points
# at the archived 2021 fritchie image, which lacks the OCP metrics and
# nvme_exporter_scrape_failures_total. The release tarball is checksum-verified here.
# The exporter shells out to nvme-cli (needs >= 2.3; Debian 13 has 2.13, same as the nodes)
# and must run as root in a privileged container.
FROM debian:13-slim AS fetch
ARG VERSION=3.0.0
ARG SHA256=ac22b5660bad07682eb74f8df78b27fd98018fce26ddef75f6fcba8e0918b711
ADD https://github.com/E4-Computer-Engineering/nvme-exporter/releases/download/v${VERSION}/nvme_exporter_${VERSION}_linux_amd64.tar.gz /tmp/e.tar.gz
RUN echo "${SHA256}  /tmp/e.tar.gz" | sha256sum -c - && mkdir /out && tar -C /out -xzf /tmp/e.tar.gz

FROM debian:13-slim
RUN apt-get update \
 && apt-get install -y --no-install-recommends nvme-cli \
 && rm -rf /var/lib/apt/lists/*
COPY --from=fetch /out/nvme_exporter /usr/bin/nvme_exporter
COPY --from=fetch /out/LICENSE /usr/share/doc/nvme_exporter/LICENSE
EXPOSE 9998
USER 0
ENTRYPOINT ["/usr/bin/nvme_exporter"]
