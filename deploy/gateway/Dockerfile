FROM traefik:v3.8.3@sha256:1b619d8d1a5b81c0669c88bb131d09e8fbf578f5105e6d4bc516121ef7db0a09

# Preserve the official Traefik binary, entrypoint and health-check utilities.
# Keep accepting subsequent fixes within the image's signed Alpine branch.
RUN apk upgrade --no-cache && \
    apk info --installed 'busybox>=1.38.0-r13' 'busybox-binsh>=1.38.0-r13' 'ssl_client>=1.38.0-r13'
