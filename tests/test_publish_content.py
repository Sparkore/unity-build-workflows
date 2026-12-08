"""
Publishing remote content (scripts/content/publish_content.py).

The storages are faked at the HTTP layer (an `opener` that records requests),
so these tests pin what goes over the wire: which files, in which order, with
which cache headers, which are skipped, and that one storage failing does not
stop the others.
"""

import io
import json
import sys
import urllib.error
import urllib.parse
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(REPO_ROOT / "scripts" / "content"))
import publish_content as pc  # noqa: E402

PROJECT, PLATFORM, BUILD = "game", "Android", "20260101-000000-abcdef"
ASSETS = f"{PROJECT}/{PLATFORM}/assets/1.2.0.1"


class FakeResponse:
    def __init__(self, status=200, body=b"", headers=None):
        self.status = status
        self._body = body
        self.headers = headers or {}

    def read(self):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class FakeNet:
    """Records requests; `existing` maps a URL substring to a Content-Length for HEAD hits."""

    def __init__(self, existing=None, fail_host=None, ccd_existing=()):
        self.requests = []
        self.existing = existing or {}
        self.fail_host = fail_host
        self.ccd_existing = ccd_existing   # path fragments CCD already has an entry for

    def __call__(self, request, timeout=None):
        self.requests.append(request)
        url = request.full_url
        if self.fail_host and self.fail_host in url:
            raise urllib.error.URLError("unreachable")
        method = request.get_method()
        if method == "HEAD":
            for fragment, size in self.existing.items():
                if fragment in url:
                    return FakeResponse(200, headers={"Content-Length": str(size)})
            raise urllib.error.HTTPError(url, 404, "nf", {}, io.BytesIO())
        if "ccd/management" in url and method == "GET":
            if any(urllib.parse.quote(f, safe="") in url for f in self.ccd_existing):
                return FakeResponse(200, json.dumps({"entryid": "e1", "content_size": 1}).encode())
            raise urllib.error.HTTPError(url, 404, "nf", {}, io.BytesIO())
        if "ccd/management" in url and method == "PUT" and "path" in json.loads(request.data):
            # Like CCD: an update by path refuses a `path` field in the body.
            raise urllib.error.HTTPError(url, 400, "found unknown field: path", {}, io.BytesIO())
        if "ccd/management" in url:
            return FakeResponse(200, json.dumps({"signed_url": "https://upload.example/x"}).encode())
        return FakeResponse(200)

    def puts(self):
        return [r for r in self.requests if r.get_method() == "PUT"]


def make_build(tmp_path, mode="full"):
    root = tmp_path / "ServerData"
    base = root / PROJECT / PLATFORM
    (base / "bundles").mkdir(parents=True)
    build_dir = base / "builds" / BUILD
    build_dir.mkdir(parents=True)
    (base / "bundles" / "remote_abc.bundle").write_bytes(b"B" * 10)
    (build_dir / "catalog_content.bin").write_bytes(b"C" * 4)
    (build_dir / "catalog_content.hash").write_bytes(b"h")
    files = [
        {"path": f"{PROJECT}/{PLATFORM}/bundles/remote_abc.bundle", "size": 10, "md5": ""},
        {"path": f"{PROJECT}/{PLATFORM}/builds/{BUILD}/catalog_content.bin", "size": 4, "md5": ""},
        {"path": f"{PROJECT}/{PLATFORM}/builds/{BUILD}/catalog_content.hash", "size": 1, "md5": ""},
    ]
    report = {"schema": 1, "project": PROJECT, "platform": PLATFORM, "buildId": BUILD, "baseline": BUILD,
              "mode": mode, "appVersion": "1.2.0", "blueprintVersion": "0.0.1", "totalBytes": 15, "files": files}
    (build_dir / "content-build.json").write_text(json.dumps(report))
    return root


R2 = {"id": "r2", "kind": "r2", "account_id": "acc", "bucket": "content",
      "public_base_url": "https://cdn.example.com", "priority": 0}
CCD = {"id": "ccd", "kind": "ccd", "project_id": "p", "environment_id": "e", "bucket_id": "b",
       "public_base_url": "https://ccd.example/?path={path}", "priority": 1}
CREDS = {"r2": {"access_key_id": "AK", "secret_access_key": "SK"}, "ccd": {"key_id": "K", "secret": "S"}}


def publish(tmp_path, monkeypatch, net, targets=(R2,), extra=()):
    root = make_build(tmp_path)
    monkeypatch.setenv("CONTENT_STORAGE_CREDENTIALS", json.dumps(CREDS))
    monkeypatch.delenv("HUB_CONTENT_REGISTER_URL", raising=False)
    argv = ["publish", "--root", str(root), "--targets", json.dumps(list(targets))] + list(extra)
    return pc.main(argv, opener=net)


def test_uploads_bundles_first_and_report_last(tmp_path, monkeypatch):
    net = FakeNet()
    assert publish(tmp_path, monkeypatch, net) == 0
    urls = [r.full_url for r in net.puts()]
    assert urls[0].endswith("/bundles/remote_abc.bundle")
    assert urls[-1].endswith(f"/{ASSETS}/content-build.json")
    assert not any("/builds/" in u for u in urls), "the build folder is renamed to its version on upload"
    assert all(u.startswith("https://acc.r2.cloudflarestorage.com/content/game/Android/") for u in urls)


def test_bundles_and_builds_are_immutable(tmp_path, monkeypatch):
    net = FakeNet()
    publish(tmp_path, monkeypatch, net)
    for request in net.puts():
        assert request.get_header("Cache-control") == pc.IMMUTABLE


def test_existing_bundle_is_skipped(tmp_path, monkeypatch, capsys):
    net = FakeNet(existing={"remote_abc.bundle": 10})
    assert publish(tmp_path, monkeypatch, net) == 0
    assert not any(r.full_url.endswith("remote_abc.bundle") for r in net.puts())
    assert "1 already there" in capsys.readouterr().out


def test_ccd_uploads_through_signed_url(tmp_path, monkeypatch):
    net = FakeNet()
    assert publish(tmp_path, monkeypatch, net, targets=(CCD,)) == 0
    signed = [r for r in net.puts() if r.full_url == "https://upload.example/x"]
    assert len(signed) == 4   # bundle, catalog .bin, .hash, report
    creates = [r for r in net.requests if r.get_method() == "POST" and r.full_url.endswith("/entries/")]
    assert creates and creates[0].get_header("Authorization").startswith("Basic ")


def test_one_storage_failing_does_not_stop_the_other(tmp_path, monkeypatch):
    net = FakeNet(fail_host="r2.cloudflarestorage.com")
    assert publish(tmp_path, monkeypatch, net, targets=(R2, CCD)) == 1
    assert any(r.full_url == "https://upload.example/x" for r in net.puts())


def test_missing_credentials_fail_closed(tmp_path, monkeypatch):
    root = make_build(tmp_path)
    monkeypatch.setenv("CONTENT_STORAGE_CREDENTIALS", "{}")
    assert pc.main(["publish", "--root", str(root), "--targets", json.dumps([R2])], opener=FakeNet()) == 1


def test_secrets_are_never_printed(tmp_path, monkeypatch, capsys):
    publish(tmp_path, monkeypatch, FakeNet(), targets=(R2, CCD))
    out = capsys.readouterr()
    assert "SK" not in out.out + out.err.replace("SKIP", "")


def test_no_report_is_an_error(tmp_path, monkeypatch):
    (tmp_path / "ServerData").mkdir()
    monkeypatch.setenv("CONTENT_STORAGE_CREDENTIALS", json.dumps(CREDS))
    assert pc.main(["publish", "--root", str(tmp_path / "ServerData"), "--targets", json.dumps([R2])], opener=FakeNet()) == 1


def test_unknown_kind_is_reported(tmp_path, monkeypatch):
    bad = dict(R2, kind="ftp")
    assert publish(tmp_path, monkeypatch, FakeNet(), targets=(bad,)) == 1


def test_hub_registration(tmp_path, monkeypatch):
    net = FakeNet()
    monkeypatch.setenv("HUB_TOKEN", "tok")
    assert publish(tmp_path, monkeypatch, net, extra=["--hub-url", "https://hub.example/api/content"]) == 0
    hub = [r for r in net.requests if r.full_url == "https://hub.example/api/content"]
    assert hub and hub[0].get_header("Authorization") == "Bearer tok"
    sent = json.loads(hub[0].data)["report"]
    assert sent["buildId"] == BUILD and sent["version"] == "1.2.0.1" and sent["baselineVersion"] == "1.2.0.1"
    assert all(f["path"].startswith(f"{ASSETS}/") or "/bundles/" in f["path"] for f in sent["files"])


def test_dry_run_uploads_nothing(tmp_path, monkeypatch):
    net = FakeNet()
    assert publish(tmp_path, monkeypatch, net, extra=["--dry-run"]) == 0
    assert net.puts() == []


def test_fetch_state(tmp_path):
    class StateNet(FakeNet):
        def __call__(self, request, timeout=None):
            return FakeResponse(200, b"STATE")

    out = tmp_path / "state" / "addressables_content_state.bin"
    assert pc.main(["fetch-state", "--url", "https://cdn.example.com/x.bin", "--out", str(out)], opener=StateNet()) == 0
    assert out.read_bytes() == b"STATE"


# ── --only, secrets on failure, Python 3.8 ───────────────────────────────────

def test_only_publishes_to_the_named_storage(tmp_path, monkeypatch):
    net = FakeNet()
    assert publish(tmp_path, monkeypatch, net, targets=(R2, CCD), extra=["--only", "r2"]) == 0
    assert not any("ccd/management" in r.full_url for r in net.requests), "--only r2 touched ccd"


def test_only_with_an_unknown_storage_is_an_error(tmp_path, monkeypatch):
    net = FakeNet()
    assert publish(tmp_path, monkeypatch, net, extra=["--only", "r3"]) == 1
    assert net.requests == [], "a typo in --only must not publish nothing and pass"


def test_a_target_without_id_is_an_error(tmp_path, monkeypatch):
    bad = {k: v for k, v in R2.items() if k != "id"}
    assert publish(tmp_path, monkeypatch, FakeNet(), targets=(bad,)) == 1


def test_secrets_are_never_printed_even_when_storages_fail(tmp_path, monkeypatch, capsys):
    secrets = {"r2": {"access_key_id": "AKIDSENTINEL123", "secret_access_key": "SECRETSENTINEL456"},
               "ccd": {"key_id": "CCDKEYSENTINEL", "secret": "CCDSECRETSENTINEL"}}
    root = make_build(tmp_path)
    summary = tmp_path / "summary.md"
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    monkeypatch.setenv("CONTENT_STORAGE_CREDENTIALS", json.dumps(secrets))
    monkeypatch.setenv("HUB_TOKEN", "HUBTOKENSENTINEL")
    for net in (FakeNet(), FakeNet(fail_host="example")):
        pc.main(["publish", "--root", str(root), "--targets", json.dumps([R2, CCD]),
                 "--hub-url", "https://hub.example/api"], opener=net)
    out = capsys.readouterr()
    text = out.out + out.err + summary.read_text(encoding="utf-8")
    for value in ("AKIDSENTINEL123", "SECRETSENTINEL456", "CCDKEYSENTINEL", "CCDSECRETSENTINEL",
                  "HUBTOKENSENTINEL"):
        assert value not in text


def test_invalid_credentials_json_does_not_echo_it(tmp_path, monkeypatch, capsys):
    root = make_build(tmp_path)
    monkeypatch.setenv("CONTENT_STORAGE_CREDENTIALS", '{"r2": {"secret_access_key": "LEAKME"')
    assert pc.main(["publish", "--root", str(root), "--targets", json.dumps([R2])], opener=FakeNet()) == 1
    out = capsys.readouterr()
    assert "LEAKME" not in out.out + out.err


def test_the_script_is_python_3_8():
    import ast
    source = (REPO_ROOT / "scripts" / "content" / "publish_content.py").read_text(encoding="utf-8")
    ast.parse(source, feature_version=(3, 8))


# ── Data releases (remote-content: data) ─────────────────────────────────────

RELEASE = "d-20260101-000000-abcdef"


def make_data_release(root):
    base = root / PROJECT / PLATFORM
    (base / "bundles").mkdir(parents=True, exist_ok=True)
    folder = base / "data" / RELEASE
    folder.mkdir(parents=True)
    (base / "bundles" / "blueprint_all.bundle").write_bytes(b"D" * 8)
    (folder / "catalog_data.bin").write_bytes(b"c" * 3)
    (folder / "catalog_data.hash").write_bytes(b"h")
    files = [
        {"path": f"{PROJECT}/{PLATFORM}/bundles/blueprint_all.bundle", "size": 8, "md5": ""},
        {"path": f"{PROJECT}/{PLATFORM}/data/{RELEASE}/catalog_data.bin", "size": 3, "md5": ""},
        {"path": f"{PROJECT}/{PLATFORM}/data/{RELEASE}/catalog_data.hash", "size": 1, "md5": ""},
    ]
    report = {"schema": 1, "kind": "data", "project": PROJECT, "platform": PLATFORM, "releaseId": RELEASE,
              "dataVersion": "0.0.2", "dataSchema": 1, "catalog": "catalog_data.bin", "totalBytes": 12, "files": files}
    (folder / "data-build.json").write_text(json.dumps(report))
    return folder / "data-build.json"


def publish_data(tmp_path, monkeypatch, net, extra=(), with_build=False):
    root = make_build(tmp_path) if with_build else tmp_path / "ServerData"
    make_data_release(root)
    monkeypatch.setenv("CONTENT_STORAGE_CREDENTIALS", json.dumps(CREDS))
    monkeypatch.setenv("HUB_TOKEN", "tok")
    monkeypatch.delenv("HUB_CONTENT_REGISTER_URL", raising=False)
    return pc.main(["publish", "--root", str(root), "--targets", json.dumps([R2])] + list(extra), opener=net)


def test_data_release_uploads_bundles_first_and_its_report_last(tmp_path, monkeypatch):
    net = FakeNet()
    assert publish_data(tmp_path, monkeypatch, net) == 0
    puts = net.puts()
    urls = [r.full_url for r in puts]
    assert urls[0].endswith("/bundles/blueprint_all.bundle")
    assert urls[-1].endswith(f"/{PROJECT}/{PLATFORM}/data/0.0.2.1/data-build.json")
    assert sum(u.endswith("data-build.json") for u in urls) == 1
    # A version folder is immutable (a new release gets a new number); its bundle too.
    assert all(r.get_header("Cache-control") == pc.IMMUTABLE for r in puts)


def test_data_release_bundle_already_on_storage_is_skipped(tmp_path, monkeypatch):
    net = FakeNet(existing={"blueprint_all.bundle": 8})
    assert publish_data(tmp_path, monkeypatch, net) == 0
    assert not any(u.full_url.endswith("blueprint_all.bundle") for u in net.puts())


def test_assets_build_and_data_release_in_one_root_are_both_published(tmp_path, monkeypatch):
    net = FakeNet()
    assert publish_data(tmp_path, monkeypatch, net, with_build=True) == 0
    urls = [r.full_url for r in net.puts()]
    assert any(u.endswith(f"/{ASSETS}/content-build.json") for u in urls)
    assert any(u.endswith(f"/{PROJECT}/{PLATFORM}/data/0.0.2.1/data-build.json") for u in urls)


def test_data_release_registers_with_the_hub_as_kind_data(tmp_path, monkeypatch):
    net = FakeNet()
    assert publish_data(tmp_path, monkeypatch, net, extra=["--hub-url", "https://hub.example/api/content"]) == 0
    hub = [r for r in net.requests if r.full_url == "https://hub.example/api/content"]
    body = json.loads(hub[0].data)
    assert body["report"]["kind"] == "data" and body["report"]["releaseId"] == RELEASE
    assert body["report"]["version"] == "0.0.2.1" and "baselineVersion" not in body["report"]
    assert body["storages"] == [{"id": "r2", "ok": True, "uploaded": 4, "skipped": 0}]  # 3 files + the report


def test_data_report_needs_its_fields(tmp_path):
    path = make_data_release(tmp_path / "ServerData")
    report = json.loads(path.read_text())
    del report["dataVersion"]
    path.write_text(json.dumps(report))
    with pytest.raises(ValueError, match="dataVersion"):
        pc.load_report(path)


# ── Versions ─────────────────────────────────────────────────────────────────

def test_first_free_finds_the_number_after_the_last_used_one():
    for used in (0, 1, 2, 3, 7, 8, 9, 100):
        calls = []
        assert pc.first_free(lambda n: calls.append(n) or n <= used) == used + 1
        assert len(calls) < 20


def test_the_next_free_number_on_every_storage_is_used(tmp_path, monkeypatch):
    # r2 has 1.2.0.1-3, ccd has 1.2.0.1-4: the version is 1.2.0.5 on both.
    existing = {f"/assets/1.2.0.{n}/content-build.json": 1 for n in (1, 2, 3)}
    net = FakeNet(existing=existing, ccd_existing=tuple(f"assets/1.2.0.{n}/content-build.json" for n in (1, 2, 3, 4)))
    assert publish(tmp_path, monkeypatch, net, targets=(R2, CCD)) == 0
    reports = [json.loads(r.data) for r in net.requests if r.data and b'"version"' in r.data and b'"buildId"' in r.data]
    assert reports and all(r["version"] == "1.2.0.5" for r in reports)


def test_an_update_continues_the_count_of_its_baselines_app_version(tmp_path, monkeypatch):
    root = make_build(tmp_path, mode="update")
    path = root / PROJECT / PLATFORM / "builds" / BUILD / "content-build.json"
    path.write_text(json.dumps(dict(json.loads(path.read_text()), appVersion="9.9.9", baseline="20250101-000000-aaaaaa")))
    monkeypatch.setenv("CONTENT_STORAGE_CREDENTIALS", json.dumps(CREDS))
    net = FakeNet(existing={"/assets/1.2.0.1/content-build.json": 1})
    argv = ["publish", "--root", str(root), "--targets", json.dumps([R2]), "--baseline-versions", json.dumps({PLATFORM: "1.2.0.1"})]
    assert pc.main(argv, opener=net) == 0
    report = json.loads(net.puts()[-1].data)
    assert report["version"] == "1.2.0.2" and report["baselineVersion"] == "1.2.0.1" and report["mode"] == "update"


def test_an_update_without_its_baseline_version_is_refused(tmp_path, monkeypatch, capsys):
    root = make_build(tmp_path, mode="update")
    monkeypatch.setenv("CONTENT_STORAGE_CREDENTIALS", json.dumps(CREDS))
    net = FakeNet()
    assert pc.main(["publish", "--root", str(root), "--targets", json.dumps([R2])], opener=net) == 1
    assert net.puts() == []
    assert "baseline's version" in capsys.readouterr().err


def test_one_data_release_gets_the_same_number_on_every_platform(tmp_path, monkeypatch):
    root = tmp_path / "ServerData"
    make_data_release(root)
    ios = root / PROJECT / "iOS" / "data" / RELEASE
    ios.mkdir(parents=True)
    (root / PROJECT / "iOS" / "bundles").mkdir(parents=True)
    (root / PROJECT / "iOS" / "bundles" / "blueprint_ios.bundle").write_bytes(b"I")
    (ios / "catalog_data.bin").write_bytes(b"c")
    (ios / "data-build.json").write_text(json.dumps({
        "schema": 1, "kind": "data", "project": PROJECT, "platform": "iOS", "releaseId": RELEASE, "dataVersion": "0.0.2",
        "dataSchema": 1, "files": [{"path": f"{PROJECT}/iOS/bundles/blueprint_ios.bundle", "size": 1, "md5": ""},
                                   {"path": f"{PROJECT}/iOS/data/{RELEASE}/catalog_data.bin", "size": 1, "md5": ""}]}))
    monkeypatch.setenv("CONTENT_STORAGE_CREDENTIALS", json.dumps(CREDS))
    # iOS already has 0.0.2.1 and 0.0.2.2, Android none: both get 0.0.2.3.
    net = FakeNet(existing={f"/{PROJECT}/iOS/data/0.0.2.{n}/data-build.json": 1 for n in (1, 2)})
    out = tmp_path / "out.txt"
    assert pc.main(["publish", "--root", str(root), "--targets", json.dumps([R2]), "--github-output", str(out)], opener=net) == 0
    assert json.loads(out.read_text().split("=", 1)[1]) == {"data-Android": "0.0.2.3", "data-iOS": "0.0.2.3"}


def test_notes_and_commit_subject_go_into_the_uploaded_report(tmp_path, monkeypatch):
    net = FakeNet()
    assert publish(tmp_path, monkeypatch, net, extra=["--notes", "Boss HP +10%", "--commit-subject", "Balance pass"]) == 0
    report = json.loads(net.puts()[-1].data)
    assert report["notes"] == "Boss HP +10%" and report["commitSubject"] == "Balance pass"


def test_a_report_without_an_app_version_is_refused(tmp_path, monkeypatch, capsys):
    root = make_build(tmp_path)
    path = root / PROJECT / PLATFORM / "builds" / BUILD / "content-build.json"
    path.write_text(json.dumps({k: v for k, v in json.loads(path.read_text()).items() if k != "appVersion"}))
    monkeypatch.setenv("CONTENT_STORAGE_CREDENTIALS", json.dumps(CREDS))
    assert pc.main(["publish", "--root", str(root), "--targets", json.dumps([R2])], opener=FakeNet()) == 1
    assert "no usable version stem" in capsys.readouterr().err


# ── resolve-baseline ─────────────────────────────────────────────────────────

class ReportNet:
    """Serves assets reports by version: {version: report}; anything else is a 404."""

    def __init__(self, reports):
        self.reports = reports
        self.urls = []

    def __call__(self, request, timeout=None):
        self.urls.append(request.full_url)
        for version, report in self.reports.items():
            if f"/assets/{version}/content-build.json" in request.full_url:
                return FakeResponse(200, json.dumps(dict(report, version=version)).encode())
        raise urllib.error.HTTPError(request.full_url, 404, "nf", {}, io.BytesIO())


def resolve(tmp_path, net, version, base="https://cdn.example.com"):
    tmp_path.mkdir(parents=True, exist_ok=True)
    out = tmp_path / "out.txt"
    code = pc.main(["resolve-baseline", "--base-url", base, "--project", PROJECT, "--platform", PLATFORM,
                    "--app-version", version, "--github-output", str(out)], opener=net)
    return code, (out.read_text() if out.exists() else "")


VERSIONS = {"1.2.0.1": {"mode": "full", "buildId": "20260101-000000-aaaaaa"},
            "1.2.0.2": {"mode": "update", "buildId": "20260102-000000-bbbbbb"},
            "1.2.0.3": {"mode": "full", "buildId": BUILD},
            "1.2.0.4": {"mode": "update", "buildId": "20260104-000000-dddddd"}}


def test_resolve_an_app_version_gives_its_last_full_build(tmp_path):
    code, out = resolve(tmp_path, ReportNet(VERSIONS), "1.2.0")
    assert code == 0
    assert f"baseline={BUILD}\n" in out and "baseline-version=1.2.0.3\n" in out
    assert f"state-url=https://cdn.example.com/{PROJECT}/{PLATFORM}/assets/1.2.0.3/addressables_content_state.bin\n" in out


def test_resolve_a_full_builds_version_and_fill_a_path_template(tmp_path):
    code, out = resolve(tmp_path, ReportNet(VERSIONS), "1.2.0.1", base="https://ccd.example/entry/?path={path}")
    assert code == 0 and "baseline-version=1.2.0.1\n" in out
    assert f"state-url=https://ccd.example/entry/?path={PROJECT}/{PLATFORM}/assets/1.2.0.1/addressables_content_state.bin" in out


def test_resolve_refuses_an_update_unknown_versions_and_bad_values(tmp_path, capsys):
    code, out = resolve(tmp_path, ReportNet(VERSIONS), "1.2.0.2")
    assert code == 1 and out == ""
    assert "content update, not a baseline" in capsys.readouterr().err
    code, _ = resolve(tmp_path / "u", ReportNet(VERSIONS), "9.9.9")
    assert code == 1 and "No baseline for 9.9.9 on Android" in capsys.readouterr().err
    code, _ = resolve(tmp_path / "b", ReportNet({}), "1.0 beta")
    assert code == 1


# ── Content packs ────────────────────────────────────────────────────────────

PACK_RELEASE = "p-20260101-000000-abcdef"


def make_pack(root, platform=PLATFORM, pack="halloween"):
    base = root / PROJECT / platform
    (base / "bundles").mkdir(parents=True, exist_ok=True)
    folder = base / "packs" / pack / PACK_RELEASE
    folder.mkdir(parents=True)
    (base / "bundles" / f"{pack}_{platform}.bundle").write_bytes(b"P" * 6)
    (folder / "catalog_pack.json").write_bytes(b"c" * 2)
    files = [{"path": f"{PROJECT}/{platform}/bundles/{pack}_{platform}.bundle", "size": 6, "md5": ""},
             {"path": f"{PROJECT}/{platform}/packs/{pack}/{PACK_RELEASE}/catalog_pack.json", "size": 2, "md5": ""}]
    (folder / "pack-build.json").write_text(json.dumps({
        "schema": 1, "kind": "pack", "project": PROJECT, "platform": platform, "pack": pack, "releaseId": PACK_RELEASE,
        "packSchema": 1, "catalog": "catalog_pack.json", "totalBytes": 8, "files": files}))


def test_a_pack_is_numbered_per_pack_with_one_number_for_every_platform(tmp_path, monkeypatch):
    root = tmp_path / "ServerData"
    make_pack(root)
    make_pack(root, platform="iOS")
    monkeypatch.setenv("CONTENT_STORAGE_CREDENTIALS", json.dumps(CREDS))
    # iOS already has halloween 1 and 2: both platforms get 3.
    net = FakeNet(existing={f"/{PROJECT}/iOS/packs/halloween/{n}/pack-build.json": 1 for n in (1, 2)})
    out = tmp_path / "out.txt"
    assert pc.main(["publish", "--root", str(root), "--targets", json.dumps([R2]), "--github-output", str(out)], opener=net) == 0
    assert json.loads(out.read_text().split("=", 1)[1]) == {"pack-halloween-Android": "3", "pack-halloween-iOS": "3"}
    urls = [r.full_url for r in net.puts()]
    assert any(u.endswith(f"/{PROJECT}/Android/packs/halloween/3/catalog_pack.json") for u in urls)
    assert any(u.endswith(f"/{PROJECT}/iOS/packs/halloween/3/pack-build.json") for u in urls)
    assert not any(PACK_RELEASE in u for u in urls), "the release-id folder is renamed to the version on upload"
    report = json.loads([r for r in net.puts() if r.full_url.endswith("/Android/packs/halloween/3/pack-build.json")][0].data)
    assert report["version"] == "3" and "baselineVersion" not in report


def test_a_pack_with_a_bad_id_is_refused(tmp_path):
    root = tmp_path / "ServerData"
    make_pack(root)
    path = root / PROJECT / PLATFORM / "packs" / "halloween" / PACK_RELEASE / "pack-build.json"
    path.write_text(json.dumps(dict(json.loads(path.read_text()), pack="../x")))
    with pytest.raises(ValueError, match="pack id"):
        pc.load_report(path)
