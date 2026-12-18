FROM alpine:3.25@sha256:deacde40308b959536d03736c06b3d40e090189155a25fe244ec5c606cf9dc2e
RUN apk add --no-cache nginx=1.30.9-r0
COPY infrastructure/proxy/nginx.conf /etc/nginx/nginx.conf
COPY infrastructure/proxy/local.conf /etc/nginx/conf.d/default.conf
COPY infrastructure/proxy/gateway.locations /etc/nginx/gateway.locations
COPY infrastructure/proxy/rate-limit.conf /etc/nginx/rate-limit.conf
STOPSIGNAL SIGQUIT
CMD ["nginx", "-g", "daemon off;"]
