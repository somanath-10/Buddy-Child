#!/bin/zsh
set -eu
cd "${0:A:h}"
print 'Local Coder Studio starts at http://127.0.0.1:8787'
print 'Copy the session token below, open that address, and connect.'
./scripts/start
