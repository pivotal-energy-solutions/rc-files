#!/usr/bin/env python3
"""render.py - renders this repo's nginx config the way tensor-infrastructure installs it, for test_routing.py.

    python3 tests/nginx/render.py --host-class production --bucket stub-bucket --out tests/nginx/out/production

Writes <out>/etc/nginx and <out>/html (usr/share/nginx/html). The placeholders and their order are those of
tensor-infrastructure infrastructure/server/base.py pull_replace_and_write_rc_file; the marketing files go only to the
host classes infrastructure/server/nginx.py installs them on. Two test-only rewrites: the bucket's S3 host becomes the
stub-s3 container, and the AWS VPC resolver becomes Docker's.
"""

import argparse
import re
import shutil
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
MARKETING_HOST_CLASSES = {"production", "staging"}
MARKETING_FILES = ("marketing.conf", "marketing-proxy.inc")
S3_HOST = "_MARKETING_BUCKET_.s3.us-west-2.amazonaws.com"
AWS_RESOLVER = "169.254.169.253"
DOCKER_RESOLVER = "127.0.0.11"


def placeholders(host_class: str, bucket: str) -> dict[str, str]:
    """The values tensor-infrastructure substitutes, in its order."""
    base = "pivotalenergy.com" if host_class == "production" else f"{host_class}.pivotalenergy.com"
    return {
        "APP_NAME": "axis",
        "APP_USER": "axis",
        "APP_GROUP": "axis",
        "DOMAIN_NAME": "pivotalenergy.com",
        "BACKEND_SUPPORT_EMAIL": "backend@example.com",
        "HOSTNAME": "test-host",
        "_HOST_CLASS_NON_PROD_": "" if host_class == "production" else host_class + ".",
        "HOST_CLASS": host_class,
        "APPLICATION_TEAM_NAME": "test",
        "BASE_SITE_URL": base,
        "SITE_URL": "https://" + base,
        "LAST_UPDATE": "2026/01/01",
        "_MARKETING_BUCKET_": bucket,
    }


def render_text(text: str, host_class: str, bucket: str) -> str:
    text = text.replace(S3_HOST, "stub-s3").replace(AWS_RESOLVER, DOCKER_RESOLVER)
    for key, value in placeholders(host_class, bucket).items():
        text = re.sub(key, value, text)
    return text


def render(host_class: str, bucket: str, out: Path) -> None:
    if out.exists():
        shutil.rmtree(out)
    for source, dest in ((REPO / "etc/nginx", out / "etc/nginx"), (REPO / "usr/share/nginx/html", out / "html")):
        for path in sorted(source.rglob("*")):
            if path.is_dir():
                continue
            if path.name in MARKETING_FILES and host_class not in MARKETING_HOST_CLASSES:
                continue
            target = dest / path.relative_to(source)
            target.parent.mkdir(parents=True, exist_ok=True)
            if path.suffix in {".png", ".ico"}:
                shutil.copyfile(path, target)
            else:
                target.write_text(render_text(path.read_text(encoding="utf-8"), host_class, bucket), encoding="utf-8")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--host-class", required=True, choices=["production", "beta", "gamma", "demo", "staging"])
    parser.add_argument("--bucket", default="stub-bucket")
    parser.add_argument("--out", required=True, type=Path)
    args = parser.parse_args()
    render(args.host_class, args.bucket, args.out)


if __name__ == "__main__":
    main()
