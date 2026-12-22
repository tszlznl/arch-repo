#!/usr/bin/env python3
"""Check upstream versions for packages in packages/*/PKGBUILD and update in-place."""

from __future__ import annotations

import argparse
import concurrent.futures
import json
import os
import re
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PACKAGES_DIR = ROOT / "packages"
GITHUB_TOKEN = os.environ.get("GITHUB_TOKEN", "")


def http_get_json(url: str) -> dict | list:
    headers = {"User-Agent": "arch-repo-updater/1.0"}
    if GITHUB_TOKEN and "api.github.com" in url:
        headers["Authorization"] = f"Bearer {GITHUB_TOKEN}"
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=15) as resp:
        return json.loads(resp.read().decode("utf-8"))


def http_get_text(url: str) -> str:
    req = urllib.request.Request(url, headers={"User-Agent": "arch-repo-updater/1.0"})
    with urllib.request.urlopen(req, timeout=15) as resp:
        return resp.read().decode("utf-8")


def url_exists(url: str) -> bool:
    req = urllib.request.Request(url, method="HEAD", headers={"User-Agent": "arch-repo-updater/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            return 200 <= resp.status < 400
    except urllib.error.HTTPError as e:
        if e.code in (403, 405):
            # Some CDNs disallow HEAD; fallback to Range GET
            req2 = urllib.request.Request(
                url, headers={"User-Agent": "arch-repo-updater/1.0", "Range": "bytes=0-0"}
            )
            try:
                with urllib.request.urlopen(req2, timeout=15) as resp2:
                    return 200 <= resp2.status < 400
            except Exception:
                return False
        return False
    except Exception:
        return False


def ver_key(ver: str) -> tuple:
    parts = re.split(r"[._-]", ver)
    key = []
    for p in parts:
        if p.isdigit():
            key.append((1, int(p), ""))
        else:
            # Pre-release tags sort before numeric releases when compared at same position
            key.append((0, 0, p))
    return tuple(key)


def is_newer(new_ver: str, old_ver: str) -> bool:
    return new_ver != old_ver and ver_key(new_ver) > ver_key(old_ver)


def parse_pkgbuild(text: str) -> dict[str, str]:
    info: dict[str, str] = {}
    for key in ("pkgname", "pkgver", "_ver", "_npmver", "pkgrel", "url"):
        m = re.search(rf"^{key}=['\"]?([^'\"\n]+)['\"]?", text, re.M)
        if m:
            info[key] = m.group(1).strip()
    m_src = re.search(r'^source=\(["\']?([^"\'\)\s]+)', text, re.M)
    if m_src:
        info["source0"] = m_src.group(1)
    return info


def check_one(pkg_dir: Path, dry_run: bool) -> str | None:
    pkg = pkg_dir.name
    pb_path = pkg_dir / "PKGBUILD"
    if not pb_path.exists():
        return None
    pb_text = pb_path.read_text(encoding="utf-8")
    info = parse_pkgbuild(pb_text)
    old_pkgver = info.get("pkgver", "")
    if not old_pkgver:
        return None

    new_raw_ver: str | None = None
    new_pkgver: str | None = None

    try:
        if pkg == "alma-bin":
            yml = http_get_text("https://updates.alma.now/latest-linux.yml")
            m = re.search(r"^version:\s*([^\s]+)", yml, re.M)
            if m:
                new_raw_ver = m.group(1).strip()
                new_pkgver = new_raw_ver.replace("-", ".")
        elif pkg == "deepseek-harness":
            data = http_get_json("https://registry.npmjs.org/@deepseek-ai/dsh")
            new_raw_ver = data.get("dist-tags", {}).get("latest")
            if new_raw_ver:
                new_pkgver = new_raw_ver.replace("-", ".")
        elif pkg == "pi-roam":
            data = http_get_json("https://registry.npmjs.org/@earendil-works/pi-roam")
            new_raw_ver = data.get("dist-tags", {}).get("latest")
            if new_raw_ver:
                new_pkgver = new_raw_ver.replace("-", ".")
        elif pkg == "incipit-bin":
            tags = http_get_json("https://api.github.com/repos/caelyreth/incipit/tags?per_page=1")
            if tags:
                tag = tags[0]["name"]
                new_raw_ver = tag.lstrip("v")
                new_pkgver = new_raw_ver.replace("-", ".")
        elif pkg == "raglex-bin":
            commit = http_get_json("https://api.github.com/repos/tszlznl/Raglex/commits/main")
            sha = commit.get("sha", "")
            m_cur = re.search(r"^_commit=([0-9a-f]+)", pb_text, re.M)
            if sha and m_cur and sha != m_cur.group(1):
                mygo = http_get_json("https://raw.githubusercontent.com/tszlznl/Raglex/main/mygo.json")
                base_ver = mygo.get("version", "0.5.7").replace("-", ".")
                new_pkgver = f"{base_ver}.g{sha[:7]}"
                updated_pb = re.sub(r"^pkgver=.*$", f"pkgver={new_pkgver}", pb_text, flags=re.M)
                updated_pb = re.sub(r"^_commit=.*$", f"_commit={sha}", updated_pb, flags=re.M)
                updated_pb = re.sub(r"^pkgrel=.*$", "pkgrel=1", updated_pb, flags=re.M)
                if not dry_run:
                    pb_path.write_text(updated_pb, encoding="utf-8")
                return f"UPDATE {pkg}: {old_pkgver} -> {new_pkgver}"
            return None
        else:
            src_hint = ""
            prebuilt_path = pkg_dir / "prebuilt.url"
            if prebuilt_path.exists():
                src_hint = prebuilt_path.read_text(encoding="utf-8").strip().splitlines()[0]
            if not src_hint:
                src_hint = info.get("source0", "")
            m_gh = re.search(r"github\.com/([^/]+/[^/]+)/releases/", src_hint)
            if not m_gh:
                return None
            repo = m_gh.group(1)
            rel = http_get_json(f"https://api.github.com/repos/{repo}/releases/latest")
            tag = rel.get("tag_name", "")
            if not tag:
                return None
            # Strip common tag prefixes (v, desktop/v, browserclaw/v)
            cleaned = re.sub(r"^(?:desktop/|browserclaw/)?v?", "", tag)
            new_raw_ver = cleaned
            new_pkgver = cleaned.replace("-", ".")
    except Exception as exc:
        return f"WARN {pkg}: check failed ({exc})"

    if not new_pkgver or not is_newer(new_pkgver, old_pkgver):
        return None

    # Prepare updated PKGBUILD and prebuilt.url content
    updated_pb = pb_text.replace(f"pkgver={old_pkgver}", f"pkgver={new_pkgver}", 1)
    updated_pb = re.sub(r"^pkgrel=.*$", "pkgrel=1", updated_pb, flags=re.M)
    if "_ver" in info and new_raw_ver:
        updated_pb = updated_pb.replace(f"_ver={info['_ver']}", f"_ver={new_raw_ver}", 1)
    if "_npmver" in info and new_raw_ver:
        updated_pb = updated_pb.replace(f"_npmver={info['_npmver']}", f"_npmver={new_raw_ver}", 1)

    prebuilt_path = pkg_dir / "prebuilt.url"
    updated_prebuilt = None
    verify_url = None
    if prebuilt_path.exists():
        old_pre = prebuilt_path.read_text(encoding="utf-8")
        old_token = info.get("_ver", old_pkgver)
        new_token = new_raw_ver or new_pkgver
        updated_prebuilt = old_pre.replace(old_token, new_token).replace(old_pkgver, new_pkgver)
        verify_url = updated_prebuilt.strip().splitlines()[0]
    else:
        # Substitute variables in source0 to verify upstream asset exists
        src0 = info.get("source0", "")
        if "::" in src0:
            src0 = src0.split("::", 1)[1]
        if src0.startswith("http"):
            verify_url = (
                src0.replace("${pkgver}", new_pkgver)
                .replace("$pkgver", new_pkgver)
                .replace("${_ver}", new_raw_ver or new_pkgver)
                .replace("${_npmver}", new_raw_ver or new_pkgver)
            )

    if verify_url and not url_exists(verify_url):
        return f"SKIP {pkg}: {old_pkgver} -> {new_pkgver} (asset not ready: {verify_url})"

    if not dry_run:
        pb_path.write_text(updated_pb, encoding="utf-8")
        if updated_prebuilt is not None:
            prebuilt_path.write_text(updated_prebuilt, encoding="utf-8")

    return f"UPDATE {pkg}: {old_pkgver} -> {new_pkgver}"


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    pkg_dirs = sorted(d for d in PACKAGES_DIR.iterdir() if d.is_dir())
    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(lambda d: check_one(d, args.dry_run), pkg_dirs))

    updates = [r for r in results if r]
    for line in updates:
        print(line)
    if not updates:
        print("All checked packages are up to date.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
