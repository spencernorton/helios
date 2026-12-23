"""Publish a tagged release and recover writes with ambiguous GitHub responses."""

import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time
from urllib.parse import quote


class APIError(RuntimeError):
    pass


def github(*arguments):
    try:
        result = subprocess.run(
            ["gh", "api", "-H", "Cache-Control: no-cache", *arguments],
            capture_output=True, text=True, timeout=180, check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise APIError("GitHub request timed out") from exc
    if result.returncode:
        raise APIError(result.stderr.strip() or "GitHub request failed")
    return result.stdout


def confirm_write(action, read, description):
    """Issue a write once, then check whether GitHub committed it."""
    error = None
    try:
        action()
    except APIError as exc:
        print(f"{description}: {exc}; checking GitHub state", file=sys.stderr)
        error = exc
    for delay in (0, 1, 2, 4, 8, 15, 30, 30):
        if delay:
            time.sleep(delay)
        try:
            value = read()
        except APIError as exc:
            error = exc
        else:
            if value:
                return value
    raise RuntimeError(f"Could not confirm {description}. Rerun to resume.") from error


def matching_release(api, endpoint, tag):
    selector = f".[] | select(.tag_name == {json.dumps(tag)}) | @json"
    rows = api(f"{endpoint}?per_page=100", "--paginate", "--jq", selector)
    releases = [json.loads(line) for line in rows.splitlines()]
    published = [release for release in releases if not release["draft"]]
    matches = published or releases
    if len(matches) > 1:
        raise RuntimeError(f"Multiple matching releases for {tag}")
    return matches[0] if matches else None


def verify_assets(release, expected):
    """Check everything already present. Missing assets may be uploaded to drafts."""
    verified = set()
    for asset in release["assets"]:
        name = asset["name"]
        if (
            name in verified
            or name not in expected
            or asset["state"] != "uploaded"
            or asset.get("digest") != expected[name]
        ):
            raise RuntimeError(f"Unexpected asset or checksum mismatch: {name}")
        verified.add(name)
    if not release["draft"] and verified != expected.keys():
        raise RuntimeError("The published release is missing expected assets")
    return verified


def publish(api, repo, tag, commit, assets, notes):
    endpoint = f"repos/{repo}/releases"
    version = tag.removeprefix("v")
    names = {
        "SHA256SUMS.txt", "source.tar.gz",
        f"helios_{version}_all.deb", f"helios_{version}_amd64.snap",
        f"Helios-{version}-arm64.dmg", f"Helios-{version}-x64-setup.exe",
    }
    if {path.name for path in assets.iterdir()} != names:
        raise RuntimeError("Release directory does not contain exactly the expected assets")
    expected = {}
    for name in names:
        with (assets / name).open("rb") as stream:
            expected[name] = f"sha256:{hashlib.file_digest(stream, 'sha256').hexdigest()}"

    def find():
        return matching_release(api, endpoint, tag)

    release = find() or confirm_write(
        lambda: api(
            endpoint, "--method", "POST", "-f", f"tag_name={tag}", "-f", f"name={tag}",
            "-f", f"target_commitish={commit}", "-f", f"body={notes}", "-F", "draft=true",
        ),
        find,
        f"draft creation for {tag}",
    )
    verified = verify_assets(release, expected)
    if not release["draft"]:
        return release["html_url"]
    if release["target_commitish"] != commit:
        raise RuntimeError(f"The draft for {tag} targets a different commit")

    release_endpoint = f"{endpoint}/{release['id']}"

    def read_release(*, published_only=False):
        result = json.loads(api(release_endpoint))
        if result["tag_name"] != tag or result["target_commitish"] != commit:
            raise RuntimeError("The draft changed during publication")
        if not published_only or not result["draft"]:
            return result

    for name in sorted(expected.keys() - verified):
        upload = f"https://uploads.github.com/{release_endpoint}/assets?name={quote(name)}"
        confirm_write(
            lambda: api(
                upload, "--method", "POST", "-H", "Content-Type: application/octet-stream",
                "--input", str(assets / name),
            ),
            lambda: name in verify_assets(read_release(), expected),
            f"upload of {name}",
        )

    release = read_release()
    if verify_assets(release, expected) != expected.keys():
        raise RuntimeError("The draft is missing expected assets")
    if release["draft"]:
        release = confirm_write(
            lambda: api(
                release_endpoint, "--method", "PATCH",
                "-F", "draft=false", "-f", f"body={notes}",
            ),
            lambda: read_release(published_only=True),
            f"publication of {tag}",
        )
    verify_assets(release, expected)
    return release["html_url"]


def release_notes(changelog, tag):
    heading = re.search(rf"^## {re.escape(tag[1:])} — .+$", changelog, re.MULTILINE)
    if not heading:
        raise RuntimeError(f"No changelog entry for {tag}")
    return re.split(r"^## ", changelog[heading.end():], maxsplit=1, flags=re.MULTILINE)[0].strip()


def main():
    tag = os.environ["RELEASE_TAG"]
    repo = os.environ["GITHUB_REPOSITORY"]
    commit = subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip()
    ref = subprocess.check_output(["git", "rev-parse", f"refs/tags/{tag}^{{commit}}"], text=True).strip()
    if commit != ref:
        raise RuntimeError(f"The checkout does not match {tag}")
    notes = release_notes(Path("CHANGELOG.md").read_text(encoding="utf-8"), tag)
    print(publish(github, repo, tag, commit, Path(sys.argv[1]), notes))


if __name__ == "__main__":
    main()
