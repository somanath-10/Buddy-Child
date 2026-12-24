FROM postgres:16.16-alpine3.25@sha256:e7642ac3e515e24afb33f63eb6a21f3326e4c0ae6110129f5ef206ee48502c93
# Alpine security rebuilds, then su-exec in place of gosu, whose Go runtime has open advisories.
RUN apk upgrade --no-cache \
    && apk add --no-cache su-exec \
    && rm /usr/local/bin/gosu \
    && ln -s /sbin/su-exec /usr/bin/gosu \
    && gosu postgres id -u
COPY guard-data.sh /usr/local/bin/buddy-guard-data
COPY mark-data.sh /docker-entrypoint-initdb.d/00-buddy-mark-data.sh
RUN chmod 0755 /usr/local/bin/buddy-guard-data /docker-entrypoint-initdb.d/00-buddy-mark-data.sh
ENTRYPOINT ["buddy-guard-data"]
CMD ["postgres"]
