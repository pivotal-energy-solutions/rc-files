#!/bin/sh
# Pulls every skin's nginx error and maintenance pages from https://pivotalenergy.com/_site/brand into
# usr/share/nginx/html/: 404.html, 50x.html and _maintenance.html for Pivotal, and the same names with -neea,
# -home-innovation or -apex for those hosts (nginx picks one by host, see etc/nginx/conf.d/default.conf). Also
# BRAND_VERSION and brand-manifest.json, which record what was written so `python3 bin/brand-fetch.py --check usr/share/nginx/html` (CI) catches hand edits.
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
    --select 'pages/pivotal/404.html=404.html,pages/pivotal/50x.html=50x.html,pages/pivotal/maintenance.html=_maintenance.html,pages/neea/404.html=404-neea.html,pages/neea/50x.html=50x-neea.html,pages/neea/maintenance.html=_maintenance-neea.html,pages/home-innovation/404.html=404-home-innovation.html,pages/home-innovation/50x.html=50x-home-innovation.html,pages/home-innovation/maintenance.html=_maintenance-home-innovation.html,pages/apex/404.html=404-apex.html,pages/apex/50x.html=50x-apex.html,pages/apex/maintenance.html=_maintenance-apex.html' \
    "$@"
