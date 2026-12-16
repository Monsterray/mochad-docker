###############################################################################
# Build Stage
###############################################################################
ARG ALPINE_BASE_IMAGE=alpine:3.22
FROM ${ALPINE_BASE_IMAGE} AS builder

LABEL stage="builder"

RUN apk add --no-cache \
    git \
    build-base \
    automake \
    autoconf \
    libtool \
    libusb-dev

WORKDIR /src

ARG MOCHAD_REPOSITORY=https://github.com/Monsterray/mochad-redux.git
ARG MOCHAD_REF
ARG MOCHAD_SOURCE_SHA
# Deprecated compatibility alias. Prefer MOCHAD_REF.
ARG MOCHAD_COMMIT
ARG MOCHAD_REDUX_REVISION
ARG REQUIRE_AUDITED_SOURCE=false

RUN set -eux; \
    git clone "${MOCHAD_REPOSITORY}" .; \
    checkout_ref="${MOCHAD_SOURCE_SHA:-${MOCHAD_REF:-develop}}"; \
    git checkout "${checkout_ref}"; \
    actual_revision="$(git rev-parse HEAD)"; \
    if [ -n "${MOCHAD_REDUX_REVISION:-}" ] && [ "${MOCHAD_REDUX_REVISION}" != "unknown" ] && [ "${MOCHAD_REDUX_REVISION}" != "${actual_revision}" ]; then \
        echo "MOCHAD_REDUX_REVISION=${MOCHAD_REDUX_REVISION} does not match checked out source ${actual_revision}" >&2; \
        exit 1; \
    fi; \
    printf '%s\n' "${actual_revision}" > /tmp/mochad-source-revision

RUN chmod +x autogen.sh

RUN ./autogen.sh

RUN make
RUN make DESTDIR=/tmp/install install

RUN set -eux; \
    mkdir -p /tmp/runtime-licenses/mochad-redux; \
    for file in COPYING NOTICE; do \
        if [ -f "$file" ]; then \
            mkdir -p "/tmp/runtime-licenses/mochad-redux/$(dirname "$file")"; \
            cp "$file" "/tmp/runtime-licenses/mochad-redux/$file"; \
        elif [ "$REQUIRE_AUDITED_SOURCE" = "true" ]; then \
            echo "Required audited source file is missing: $file" >&2; \
            exit 1; \
        else \
            printf 'Source checkout did not provide %s. Use audited mochad-redux source for release images.\n' "$file" > "/tmp/runtime-licenses/mochad-redux/$(basename "$file").missing"; \
        fi; \
    done; \
    lineage_source=docs/research/source-lineage.md; \
    if [ -f "$lineage_source" ]; then \
        mkdir -p /tmp/runtime-licenses/mochad-redux/docs; \
        cp "$lineage_source" /tmp/runtime-licenses/mochad-redux/docs/source-lineage.md; \
    elif [ "$REQUIRE_AUDITED_SOURCE" = "true" ]; then \
        echo "Required audited source file is missing: $lineage_source" >&2; \
        exit 1; \
    else \
        printf 'Source checkout did not provide %s. Use audited mochad-redux source for release images.\n' "$lineage_source" > /tmp/runtime-licenses/mochad-redux/source-lineage.md.missing; \
    fi; \
    mkdir -p /tmp/runtime-support; \
    installed_udev=/tmp/install/usr/local/share/mochad-redux/templates/91-usb-x10-controllers.rules.in; \
    if [ -f "$installed_udev" ]; then \
        sed 's/@USB_GROUP@/x10/g' "$installed_udev" > /tmp/runtime-support/91-usb-x10-controllers.rules; \
    else \
        legacy_udev="$(find /src -type f -name 91-usb-x10-controllers.rules -print -quit)"; \
        if [ -z "$legacy_udev" ]; then \
            echo "Installed source did not provide a USB udev rule" >&2; \
            exit 1; \
        fi; \
        cp "$legacy_udev" /tmp/runtime-support/91-usb-x10-controllers.rules; \
    fi


###############################################################################
# Runtime Stage
###############################################################################
FROM ${ALPINE_BASE_IMAGE}

ARG BUILD_DATE=1970-01-01T00:00:00Z
ARG VCS_REF=unknown
ARG IMAGE_VERSION
ARG ALPINE_IMAGE=docker.io/library/alpine:3.22
ARG ALPINE_DIGEST=unknown
ARG MOCHAD_REPOSITORY=https://github.com/Monsterray/mochad-redux.git
ARG MOCHAD_REF=develop
ARG MOCHAD_SOURCE_SHA=unknown
ARG MOCHAD_REDUX_REVISION=unknown
ARG MOCHAD_REDUX_VERSION=unknown

LABEL org.opencontainers.image.title="mochad-docker"
LABEL org.opencontainers.image.description="X10 CM15A CM19A USB automation daemon"
LABEL org.opencontainers.image.version="${IMAGE_VERSION}"
LABEL org.opencontainers.image.created="${BUILD_DATE}"
LABEL org.opencontainers.image.revision="${VCS_REF}"
LABEL org.opencontainers.image.vendor="Monsterray"
LABEL org.opencontainers.image.url="https://github.com/Monsterray/mochad-docker"
LABEL org.opencontainers.image.source="https://github.com/Monsterray/mochad-docker"
LABEL org.opencontainers.image.documentation="https://github.com/Monsterray/mochad-docker"
LABEL org.opencontainers.image.licenses="MIT AND GPL-3.0-or-later"
LABEL org.opencontainers.image.base.name="${ALPINE_IMAGE}"
LABEL org.opencontainers.image.base.digest="${ALPINE_DIGEST}"
LABEL io.github.monsterray.mochad-redux.repository="${MOCHAD_REPOSITORY}"
LABEL io.github.monsterray.mochad-redux.revision="${MOCHAD_REDUX_REVISION}"
LABEL io.github.monsterray.mochad-redux.version="${MOCHAD_REDUX_VERSION}"

RUN apk add --no-cache \
    libusb \
    su-exec \
    tini \
    tzdata \
    python3

COPY --from=builder \
    /tmp/install/usr/local/bin/mochad \
    /usr/local/bin/mochad
COPY --from=builder \
    /tmp/mochad-source-revision \
    /usr/share/mochad-docker/mochad-source-revision

# Docker doesn't like systemd files or udev rules
COPY --from=builder \
    /tmp/runtime-support/91-usb-x10-controllers.rules \
    /usr/share/mochad/91-usb-x10-controllers.rules

RUN mkdir -p /usr/share/licenses/mochad-docker /usr/share/licenses/mochad-redux
COPY LICENSE.md /usr/share/licenses/mochad-docker/LICENSE.md
COPY --from=builder \
    /tmp/runtime-licenses/mochad-redux/ \
    /usr/share/licenses/mochad-redux/

RUN set -eu; \
    source_sha="$(cat /usr/share/mochad-docker/mochad-source-revision)"; \
    printf '{\n' > /usr/share/mochad-docker/build-info.json; \
    printf '  "name": "mochad-docker",\n' >> /usr/share/mochad-docker/build-info.json; \
    printf '  "version": "%s",\n' "$IMAGE_VERSION" >> /usr/share/mochad-docker/build-info.json; \
    printf '  "mochad_repository": "%s",\n' "$MOCHAD_REPOSITORY" >> /usr/share/mochad-docker/build-info.json; \
    printf '  "mochad_source_sha": "%s",\n' "$source_sha" >> /usr/share/mochad-docker/build-info.json; \
    printf '  "mochad_redux_version": "%s",\n' "$MOCHAD_REDUX_VERSION" >> /usr/share/mochad-docker/build-info.json; \
    printf '  "alpine_image": "%s",\n' "$ALPINE_IMAGE" >> /usr/share/mochad-docker/build-info.json; \
    printf '  "alpine_digest": "%s"\n' "$ALPINE_DIGEST" >> /usr/share/mochad-docker/build-info.json; \
    printf '}\n' >> /usr/share/mochad-docker/build-info.json; \
    rm /usr/share/mochad-docker/mochad-source-revision
EXPOSE 1099/tcp 1100/tcp 1101/tcp

COPY mochad-entrypoint.sh /usr/local/bin/mochad-entrypoint.sh
COPY mochad-healthcheck.py /usr/local/bin/mochad-healthcheck.py
COPY mochad-healthcheck.sh /usr/local/bin/mochad-healthcheck.sh
RUN chmod +x /usr/local/bin/mochad-entrypoint.sh /usr/local/bin/mochad-healthcheck.sh \
    && mkdir -p /config

ENV PUID=911
ENV PGID=911
ENV USB_GID=auto
ENV USB_DEBUG=false
ENV TZ=UTC
ENV UMASK=022
ENV MOCHAD_FOREGROUND=true
ENV MOCHAD_RAW_DATA=false
ENV MOCHAD_BIND=0.0.0.0
ENV MOCHAD_PORT=1099
ENV MOCHAD_LOG_LEVEL=info
ENV MOCHAD_XML_ENABLED=true
ENV MOCHAD_XML_PORT=1100
ENV MOCHAD_OPENREMOTE_ENABLED=true
ENV MOCHAD_OPENREMOTE_PORT=1101
ENV MOCHAD_SHOW_VERSION=false
ENV MOCHAD_SHOW_HELP=false
ENV MOCHAD_ARGS=""
ENV HEALTHCHECK_MODE=health
ENV HEALTHCHECK_REQUIRE_USB=false
ENV HEALTHCHECK_TIMEOUT=3

VOLUME ["/config"]

HEALTHCHECK --interval=30s \
            --timeout=5s \
            --start-period=10s \
            --retries=3 \
CMD ["/usr/local/bin/mochad-healthcheck.sh"]

ENTRYPOINT ["/sbin/tini","--"]

CMD ["/usr/local/bin/mochad-entrypoint.sh"]
