FROM postgres:19.0@sha256:a3b48114862b375a73475637947e96ac529f8833eb805f85e9b3c7257e5f03e8
LABEL io.share-sentinel.postgres-base="postgres:19.0@sha256:a3b48114862b375a73475637947e96ac529f8833eb805f85e9b3c7257e5f03e8"

# Both official scripts drop privileges before running Postgres. Use Debian's
# existing util-linux helper and fail the build if upstream changes either call.
RUN set -eu; \
    cd /usr/local/bin; \
    for script in docker-entrypoint.sh docker-ensure-initdb.sh; do \
        test "$(grep -c 'exec gosu postgres ' "$script")" = 1; \
        sed -i 's|exec gosu postgres |HOME=/var/lib/postgresql exec /usr/bin/setpriv --reuid=postgres --regid=postgres --init-groups -- |' "$script"; \
        bash -n "$script"; \
    done; \
    rm /usr/local/bin/gosu; \
    test "$(getent passwd postgres | cut -d: -f6)" = /var/lib/postgresql; \
    test "$(setpriv --reuid=postgres --regid=postgres --init-groups -- id -u)" = 999; \
    test "$(setpriv --reuid=postgres --regid=postgres --init-groups -- id -g)" = 999
