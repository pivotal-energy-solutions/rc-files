#!/bin/sh
# Pulls the Pivotal-themed nginx error and maintenance pages from https://pivotalenergy.com/_site/brand into
# usr/share/nginx/html/ (404.html, 50x.html, _maintenance.html), plus BRAND_VERSION and brand-manifest.json, which
# record what was written so `python3 bin/brand-fetch.py --check usr/share/nginx/html` (CI) catches hand edits.
#
#     sh bin/brand-fetch.sh [extra brand-fetch flags]
#
# Run it to refresh the committed copy, e.g. after a brand release, then commit the result. To generate from a local
# build of pivotal-website's packages/brand instead of the live site: sh bin/brand-fetch.sh --from-dir <brand>/dist
#
# The pages are generated: never edit them by hand. Change the tokens in pivotal-energy-solutions/pivotal-website
# (packages/brand). _maintenance.html keeps its leading underscore: tensor-infrastructure's maintenance toggle renames
# it to maintenance.html. tensor-infrastructure runs the same fetch at deploy (infrastructure/server/nginx.py) and
# falls back to this committed copy; a brand fetch never fails a deploy.
set -eu

cd "$(dirname "$0")/.."

exec python3 bin/brand-fetch.py \
    --fetch-or-keep \
    --out usr/share/nginx/html \
    --select 'pages/pivotal/404.html=404.html,pages/pivotal/50x.html=50x.html,pages/pivotal/maintenance.html=_maintenance.html' \
    "$@"
