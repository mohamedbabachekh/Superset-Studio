#!/bin/sh
# Copies Superset's static files (JS, CSS, fonts, images) out of the running image into ./superset-static, which
# devkit-proxy serves at /static/ (nginx-default.conf.template). Run after an image upgrade, then
# `docker compose restart devkit-proxy`. Until then a file missing from the copy still comes from Superset.
set -eu
cd "$(dirname "$0")"
rm -rf superset-static.new
mkdir -p superset-static.new
docker compose cp superset-devkit:/app/superset/static superset-static.new/static
chmod -R a+rX superset-static.new
rm -rf superset-static.old
[ -d superset-static ] && mv superset-static superset-static.old
mv superset-static.new superset-static
rm -rf superset-static.old
echo "$(find superset-static -type f | wc -l) files, $(du -sh superset-static | cut -f1)"
