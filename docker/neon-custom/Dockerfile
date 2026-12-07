# maxjeffwell/neon-custom — self-hosted Neon (PostgreSQL 14) image used by the KubeBlocks Neon addon
# for every component (compute, pageserver, safekeeper, broker) and by TenantFlow's per-tenant computes.
#
#   pg14-1.0.0 (2026-04-07): perconalab/neon:pg14-1.0.0 plus extensions copied from
#       neondatabase/compute-node-v14: uuid-ossp (+ libossp-uuid), pgvector 0.8.0, btree_gin, pg_trgm.
#       Built by hand; this file starts from that image because its Dockerfile was never kept.
#   pg14-1.1.0 (2026-12-07): adds pg_stat_statements and pg_buffercache, for query monitoring (PMM).
#       pg_stat_statements only collects when it is in shared_preload_libraries (set in the addon's
#       spec.json, next to `neon`); shipping the files alone changes nothing at run time.
#
# Build:  docker build -t maxjeffwell/neon-custom:pg14-1.1.0 docker/neon-custom
#
# Both extensions are COMPILED HERE, from the PostgreSQL source the base image already carries
# (/opt/neondatabase-neon/vendor/postgres-v14, the exact tree its server was built from).
# Do not copy them from a newer Neon compute image: a library built for Neon's 2025 PostgreSQL 14
# loads into this 2023 build without complaint and then reports garbage (execution times of 0,
# impossible block counts), because Neon changed the layout of the executor's counters in between.
# Its SQL scripts also fail here (they use a setting, neon.privileged_role_name, this build lacks).
FROM maxjeffwell/neon-custom:pg14-1.0.0 AS build
USER root
ENV PGC=/opt/neondatabase-neon/pg_install/v14/bin/pg_config
# INSTALL= is overridden because the build files point at an install helper from the packager's
# own machine (/home/cloud-user/rpmbuild/...), which does not exist in the image.
RUN set -e; for e in pg_stat_statements pg_buffercache; do \
      cp -r /opt/neondatabase-neon/vendor/postgres-v14/contrib/$e /tmp/$e; \
      make -C /tmp/$e USE_PGXS=1 PG_CONFIG=$PGC; \
      make -C /tmp/$e USE_PGXS=1 PG_CONFIG=$PGC DESTDIR=/out INSTALL=/usr/bin/install install; \
    done; find /out -type f | sort

FROM maxjeffwell/neon-custom:pg14-1.0.0
USER root
COPY --from=build /out/opt/neondatabase-neon/pg_install/v14/ /opt/neondatabase-neon/pg_install/v14/
USER neonuser
