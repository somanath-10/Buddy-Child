FROM python:3.12.16-alpine3.25@sha256:3ed2b2d6f92e4b4fce1ae0ea0e6759f05799626387ec288962e947565ab7d3dc
# Offline, so nothing can be updated here: remove what the fixture does not use instead,
# including the shell and the package manager. The last step puts back /tmp, which the fixture
# must find unwritable, and clears links to the removed tools.
RUN rm -rf /usr/local/lib/python3.12/site-packages/pip* /usr/local/lib/python3.12/ensurepip \
        /usr/local/bin/pip* \
    && apk add --no-network --no-progress alpine-release musl zlib libcrypto3 \
    && apk del --no-network --no-progress .python-rundeps alpine-baselayout alpine-keys apk-tools \
        busybox ca-certificates musl-utils tzdata
RUN ["/usr/local/bin/python", "-I", "-S", "-c", "import os; os.path.isdir('/tmp') or os.mkdir('/tmp'); os.chmod('/tmp', 0o1777); [os.unlink(p) for d in ('/bin', '/sbin', '/usr/bin', '/usr/sbin') if os.path.isdir(d) for p in (os.path.join(d, n) for n in os.listdir(d)) if os.path.islink(p) and not os.path.exists(p)]"]
WORKDIR /fixture
COPY calc.py checks.py baseline/
COPY fixture-readme.txt baseline/README.md
COPY solved.py answer/calc.py
COPY checks.py answer/
COPY fixture.py ./
USER 65532:65532
ENTRYPOINT ["/usr/local/bin/python", "-I", "-B", "-S", "/fixture/fixture.py"]
