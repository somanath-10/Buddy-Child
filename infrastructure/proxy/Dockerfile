FROM alpine:3.25@sha256:deacde40308b959536d03736c06b3d40e090189155a25fe244ec5c606cf9dc2e
# Fuzzy-pin the upstream version so Alpine security rebuilds (-rN) still install.
RUN apk upgrade --no-cache \
    && apk add --no-cache "nginx~1.30.9" \
    && mkdir -p /run/nginx /var/lib/nginx/tmp \
    && chown -R 65532:65532 /run/nginx /var/lib/nginx /var/log/nginx
COPY infrastructure/proxy/nginx.conf /etc/nginx/nginx.conf
COPY infrastructure/proxy/local.conf /etc/nginx/conf.d/default.conf
COPY infrastructure/proxy/gateway.locations /etc/nginx/gateway.locations
COPY infrastructure/proxy/rate-limit.conf /etc/nginx/rate-limit.conf
# The edge listens on unprivileged ports only and never needs root.
USER 65532:65532
STOPSIGNAL SIGQUIT
CMD ["nginx", "-g", "daemon off;"]
