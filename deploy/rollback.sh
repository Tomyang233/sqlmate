#!/bin/sh
set -eu
cd "$(dirname "$0")/.."
export DEPLOY_PATH="$PWD" ROLLBACK=true
exec sh deploy/release.sh
