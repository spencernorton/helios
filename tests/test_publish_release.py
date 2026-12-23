import hashlib
import importlib.util
import json
import re
from pathlib import Path

import pytest


_SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "publish_release.py"
_SPEC = importlib.util.spec_from_file_location("publish_release", _SCRIPT)
publisher = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(publisher)

REPO = "example/helios"
TAG = "v1.2.3"
COMMIT = "a" * 40
ENDPOINT = f"repos/{REPO}/releases"
VERSIONS = (
    "helios_1.2.3_all.deb", "helios_1.2.3_amd64.snap", "Helios-1.2.3-arm64.dmg", "Helios-1.2.3-x64-setup.exe",
)


class ReleaseAPI:
    def __init__(self, *, fail_after_write=False):
        self.release = None
        self.writes = []
        self.fail_after_write = fail_after_write

    def __call__(self, endpoint, *args):
        if "--method" not in args:
            if endpoint == f"{ENDPOINT}?per_page=100" and self.release is None:
                return ""
            assert endpoint in (f"{ENDPOINT}?per_page=100", f"{ENDPOINT}/17")
            return json.dumps(self.release)

        self.writes.append(endpoint)
        if endpoint == ENDPOINT:
            assert self.release is None
            assert "draft=true" in args and f"target_commitish={COMMIT}" in args
            self.release = {"id": 17, "tag_name": TAG, "target_commitish": COMMIT,
                            "draft": True, "assets": [], "html_url": f"https://example.com/{TAG}"}
        elif endpoint == f"{ENDPOINT}/17":
            assert "draft=false" in args
            assert len(self.release["assets"]) == 6
            self.release["draft"] = False
        else:
            assert endpoint.startswith(f"https://uploads.github.com/{ENDPOINT}/17/assets?name=")
            assert self.release["draft"]
            path = Path(args[args.index("--input") + 1])
            digest = hashlib.sha256(path.read_bytes()).hexdigest()
            assert all(asset["name"] != path.name for asset in self.release["assets"])
            self.release["assets"].append(
                {"state": "uploaded", "name": path.name, "digest": f"sha256:{digest}"}
            )
        if self.fail_after_write:
            raise publisher.APIError("HTTP 500")
        return ""


@pytest.fixture
def assets(tmp_path):
    directory = tmp_path / "release-assets"
    directory.mkdir()
    for name in ("SHA256SUMS.txt", "source.tar.gz", *VERSIONS):
        (directory / name).write_text(name)
    return directory


def test_a_release_has_all_four_versions_or_does_not_happen(assets):
    workflow = (_SCRIPT.parents[1] / ".github/workflows/release.yml").read_text(encoding="utf-8")
    assert re.search(r"^  publish:\n    needs: \[build, snap, macos, windows\]$", workflow, re.MULTILINE)
    for name in VERSIONS:
        api, package = ReleaseAPI(), assets / name
        content = package.read_bytes()
        package.unlink()
        with pytest.raises(RuntimeError, match="expected assets"):
            publisher.publish(api, REPO, TAG, COMMIT, assets, "Release notes")
        assert not api.writes
        package.write_bytes(content)


def test_a_job_that_got_no_machine_starts_again():
    """GitHub knows the other workflows only by their names, and says nothing when one is wrong."""
    workflows = _SCRIPT.parents[1] / ".github/workflows"
    named = [re.search(r"^name: (.+)$", (workflows / f"{file}.yml").read_text(encoding="utf-8"), re.MULTILINE)[1]
             for file in ("macos", "release")]
    assert f"workflows: [{', '.join(named)}]" in (workflows / "again.yml").read_text(encoding="utf-8")


def test_only_one_job_counts_as_the_check_that_main_requires():
    """That check is "tests". GitHub knows it only by its name, and takes any job called so for it."""
    workflows = "".join(file.read_text(encoding="utf-8")
                        for file in (_SCRIPT.parents[1] / ".github/workflows").glob("*.yml"))
    jobs = re.findall(r"^  ([\w-]+):\n(?:    name: (.+)\n)?", workflows, re.MULTILINE)
    assert [name or job for job, name in jobs].count("tests") == 1


def test_recovers_when_github_commits_writes_but_returns_http_500(assets):
    api = ReleaseAPI(fail_after_write=True)
    assert publisher.publish(api, REPO, TAG, COMMIT, assets, "Release notes") == f"https://example.com/{TAG}"
    assert not api.release["draft"]
    assert api.writes[0] == ENDPOINT
    assert api.writes[-1] == f"{ENDPOINT}/17"
    assert len(api.writes) == 8
    assert len(set(api.writes)) == 8

    publisher.publish(api, REPO, TAG, COMMIT, assets, "Release notes")
    assert len(api.writes) == 8


def test_resumes_partial_draft_and_checks_existing_asset(assets):
    api = ReleaseAPI()
    api(ENDPOINT, "--method", "POST", "draft=true", f"target_commitish={COMMIT}")
    upload = f"https://uploads.github.com/{ENDPOINT}/17/assets?name=source.tar.gz"
    api(upload, "--method", "POST", "--input", str(assets / "source.tar.gz"))
    publisher.publish(api, REPO, TAG, COMMIT, assets, "Release notes")
    assert api.writes.count(upload) == 1
    assert not api.release["draft"]


@pytest.mark.parametrize("draft", [True, False])
def test_checksum_mismatch_prevents_publication_or_replacement(assets, draft):
    api = ReleaseAPI()
    api(ENDPOINT, "--method", "POST", "draft=true", f"target_commitish={COMMIT}")
    api.release["draft"] = draft
    api.release["assets"] = [{"name": "source.tar.gz", "state": "uploaded", "digest": "sha256:wrong"}]
    with pytest.raises(RuntimeError, match="checksum mismatch"):
        publisher.publish(api, REPO, TAG, COMMIT, assets, "Release notes")
    assert api.writes == [ENDPOINT]


def test_release_notes_use_only_the_tagged_entry():
    changelog = "# Changelog\n\n## 1.2.3 — date\n\n### Fixes\n- One fix.\n\n## 1.2.2 — date\n- Older notes."
    assert publisher.release_notes(changelog, TAG) == "### Fixes\n- One fix."
