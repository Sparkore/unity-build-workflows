#!/usr/bin/env python3
"""
publish_content.py
Upload a remote-content build (Addressables bundles + catalog) to one or more
storages under a readable version, and tell a hub about it.

The Unity side writes, per build, a `content-build.json` report (a data
release: `data-build.json`) listing every file to publish. The storage holds
versions only; which version each environment serves is decided in the hub,
which writes `live.json`:

    {project}/{platform}/bundles/{bundle}          immutable, content-hashed names shared by every version
    {project}/{platform}/assets/{version}/...      one assets build: catalog, content-build.json, content state
    {project}/{platform}/data/{version}/...        one data release: data catalog, data-build.json
    {project}/{platform}/live.json                 written by the hub only: what each environment serves

Versions are readable and never reused:

    assets  {appVersion}.{n}         0.0.1.3: the 3rd assets build for app 0.0.1 (the full build that makes
                                     a baseline is numbered too; its content updates continue the count)
    data    {blueprintVersion}.{n}   0.0.1.4: the 4th release of blueprint data 0.0.1, the same number on
                                     every platform of one release

The number is allocated here, at publish time, as the first one free on every
storage (each version's report is its marker; the hub never deletes a report,
so there are no gaps). Unity builds into builds/{buildId}/ and data/{releaseId}/;
the files are uploaded under the version folder and the uploaded report gains
`version`, `baselineVersion`, `notes` and `commitSubject`. The build id and
release id stay in the report for traceability.

`resolve-baseline` turns an app version (or an assets version) into the
baseline of a content update by reading the reports from a public URL.

Storages come from a JSON list (the CONTENT_TARGETS repository variable):

    [{"id": "r2",  "kind": "r2",  "account_id": "...", "bucket": "content",
      "public_base_url": "https://cdn.example.com", "priority": 0},
     {"id": "ccd", "kind": "ccd", "project_id": "...", "environment_id": "...",
      "bucket_id": "...", "public_base_url": "https://...?path={path}", "priority": 1},
     {"id": "s3",  "kind": "s3",  "endpoint": "https://s3.example.com", "bucket": "b",
      "region": "us-east-1", "public_base_url": "https://b.example.com", "priority": 2}]

Credentials never sit in that list. They come from one JSON secret
(CONTENT_STORAGE_CREDENTIALS), keyed by storage id:

    {"r2":  {"access_key_id": "...", "secret_access_key": "..."},
     "ccd": {"key_id": "...", "secret": "..."}}

so a new storage needs no workflow change. Secrets are read from the
environment and never printed or put on a command line. SigV4 is signed here
with hmac/hashlib (no aws-cli on most self-hosted runners), like
scripts/common/publish_build.py.

Bundles whose name already exists on a storage are skipped (the name carries
the content hash). The report itself is uploaded last, so a build whose
report is present is complete on that storage.

Exit code: 0 when every storage got every file, 1 otherwise. One storage
failing does not stop the others.
"""

import argparse
import base64
import datetime
import hashlib
import hmac
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

REPORT_FILE = "content-build.json"
DATA_REPORT_FILE = "data-build.json"
PACK_REPORT_FILE = "pack-build.json"
PACK_ID_PATTERN = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
STATE_FILE = "addressables_content_state.bin"
ASSETS_DIR = "assets"
DATA_DIR = "data"
PACKS_DIR = "packs"
# A version part: letters, digits, '.', '_' and '-' (an app version "0.0.1", a blueprint version "0.0.1").
VERSION_PATTERN = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
# An assets or data version: a version part, then ".{n}".
NUMBERED_PATTERN = re.compile(r"^([A-Za-z0-9._-]{1,60})\.([0-9]{1,6})$")
NOTES_MAX = 2000

IMMUTABLE = "public, max-age=31536000, immutable"

CONTENT_TYPES = {
    ".json": "application/json",
    ".hash": "text/plain",
    ".bin": "application/octet-stream",
    ".bundle": "application/octet-stream",
}

CCD_API = "https://services.api.unity.com/ccd/management/v1"


def log(message):
    print(f"[publish-content] {message}", flush=True)


def warn(message):
    print(f"::warning::{message}", flush=True)


def error(message):
    print(f"::error::{message}", file=sys.stderr, flush=True)


def content_type(path):
    return CONTENT_TYPES.get(Path(path).suffix.lower(), "application/octet-stream")


def cache_control(storage_path):
    return IMMUTABLE


# ── S3 / R2 ──────────────────────────────────────────────────────────────────

def _sign_key(secret, date_stamp, region, service):
    key = ("AWS4" + secret).encode()
    for part in (date_stamp, region, service, "aws4_request"):
        key = hmac.new(key, part.encode(), hashlib.sha256).digest()
    return key


class S3Storage:
    """Any S3-compatible bucket; Cloudflare R2 is kind "r2" (endpoint from the account id)."""

    def __init__(self, target, credentials, opener=None):
        self.id = target["id"]
        if target.get("kind") == "r2" and not target.get("endpoint"):
            target = dict(target, endpoint=f"https://{target['account_id']}.r2.cloudflarestorage.com")
        self.endpoint = target["endpoint"].rstrip("/")
        self.bucket = target["bucket"]
        self.region = target.get("region") or "auto"
        self.access_key = credentials.get("access_key_id", "")
        self.secret_key = credentials.get("secret_access_key", "")
        if not self.access_key or not self.secret_key:
            raise ValueError(f"storage '{self.id}': credentials need access_key_id and secret_access_key")
        self.opener = opener or urllib.request.urlopen

    def _request(self, method, key, body=b"", headers=None):
        parsed = urllib.parse.urlparse(self.endpoint)
        host = parsed.netloc
        canonical_uri = "/" + urllib.parse.quote(f"{self.bucket}/{key}", safe="/-_.~")
        payload_hash = hashlib.sha256(body).hexdigest()
        now = datetime.datetime.now(datetime.timezone.utc)
        amz_date = now.strftime("%Y%m%dT%H%M%SZ")
        date_stamp = now.strftime("%Y%m%d")

        signed = {"host": host, "x-amz-content-sha256": payload_hash, "x-amz-date": amz_date}
        for name, value in (headers or {}).items():
            signed[name.lower()] = value
        names = sorted(signed)
        canonical_headers = "".join(f"{n}:{signed[n]}\n" for n in names)
        signed_headers = ";".join(names)
        canonical_request = "\n".join([method, canonical_uri, "", canonical_headers, signed_headers, payload_hash])
        scope = f"{date_stamp}/{self.region}/s3/aws4_request"
        string_to_sign = "\n".join(["AWS4-HMAC-SHA256", amz_date, scope,
                                    hashlib.sha256(canonical_request.encode()).hexdigest()])
        signature = hmac.new(_sign_key(self.secret_key, date_stamp, self.region, "s3"),
                             string_to_sign.encode(), hashlib.sha256).hexdigest()
        request_headers = {n: signed[n] for n in names if n != "host"}
        request_headers["Authorization"] = (f"AWS4-HMAC-SHA256 Credential={self.access_key}/{scope}, "
                                            f"SignedHeaders={signed_headers}, Signature={signature}")
        request = urllib.request.Request(f"{parsed.scheme}://{host}{canonical_uri}",
                                         data=body if method == "PUT" else None,
                                         method=method, headers=request_headers)
        return self.opener(request, timeout=600)

    def exists(self, key, size=None):
        try:
            with self._request("HEAD", key) as response:
                length = response.headers.get("Content-Length")
                return response.status == 200 and (size is None or length is None or int(length) == size)
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                return False
            raise

    def put(self, key, body, ctype, cache):
        with self._request("PUT", key, body, {"content-type": ctype, "cache-control": cache}) as response:
            if response.status not in (200, 201):
                raise RuntimeError(f"unexpected status {response.status}")


# ── Unity Cloud Content Delivery ─────────────────────────────────────────────

class CcdStorage:
    """Unity CCD bucket entries, addressed by path (the game reads entry_by_path/content)."""

    def __init__(self, target, credentials, opener=None):
        self.id = target["id"]
        key_id = credentials.get("key_id", "")
        secret = credentials.get("secret", "")
        if not key_id or not secret:
            raise ValueError(f"storage '{self.id}': credentials need key_id and secret (a UGS service account)")
        self.auth = "Basic " + base64.b64encode(f"{key_id}:{secret}".encode()).decode()
        self.base = (f"{CCD_API}/projects/{target['project_id']}/environments/{target['environment_id']}"
                     f"/buckets/{target['bucket_id']}")
        self.opener = opener or urllib.request.urlopen

    def _call(self, method, url, payload=None):
        data = json.dumps(payload).encode() if payload is not None else None
        request = urllib.request.Request(url, data=data, method=method, headers={
            "Authorization": self.auth, "Content-Type": "application/json", "Accept": "application/json"})
        with self.opener(request, timeout=120) as response:
            raw = response.read()
            return json.loads(raw.decode()) if raw else {}

    def _entry(self, key):
        try:
            return self._call("GET", f"{self.base}/entry_by_path/?path={urllib.parse.quote(key, safe='')}")
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                return None
            raise

    def exists(self, key, size=None):
        entry = self._entry(key)
        return bool(entry) and (size is None or int(entry.get("content_size", -1)) == size)

    def put(self, key, body, ctype, cache):
        payload = {"content_hash": hashlib.md5(body).hexdigest(),
                   "content_size": len(body), "content_type": ctype, "signed_url": True}
        entry = self._entry(key)
        if entry is None:
            created = self._call("POST", f"{self.base}/entries/", {"path": key, **payload})
        else:
            # Updating by path: CCD refuses a `path` field in the body (400 "found unknown field: path").
            created = self._call("PUT", f"{self.base}/entry_by_path/?path={urllib.parse.quote(key, safe='')}", payload)
        signed_url = created.get("signed_url")
        if not signed_url:
            raise RuntimeError("CCD returned no signed upload url")
        request = urllib.request.Request(signed_url, data=body, method="PUT", headers={"Content-Type": ctype})
        with self.opener(request, timeout=600) as response:
            if response.status not in (200, 201, 204):
                raise RuntimeError(f"unexpected status {response.status}")


KINDS = {"r2": S3Storage, "s3": S3Storage, "ccd": CcdStorage}


def make_storage(target, credentials, opener=None):
    kind = (target.get("kind") or "").lower()
    if kind not in KINDS:
        raise ValueError(f"storage '{target.get('id')}': unknown kind '{kind}' (r2, s3, ccd)")
    return KINDS[kind](target, credentials.get(target["id"], {}), opener)


# ── Publishing ───────────────────────────────────────────────────────────────

def kind_of(report):
    """assets (a content build), data (a data release) or pack (a content pack)."""
    kind = report.get("kind")
    return kind if kind in ("data", "pack") else "assets"


def is_data(report):
    return kind_of(report) == "data"


def is_pack(report):
    return kind_of(report) == "pack"


REQUIRED = {
    "assets": ("project", "platform", "buildId", "baseline", "files"),
    "data": ("project", "platform", "releaseId", "dataVersion", "files"),
    "pack": ("project", "platform", "pack", "releaseId", "files"),
}


def load_report(path):
    report = json.loads(Path(path).read_text(encoding="utf-8"))
    for field in REQUIRED[kind_of(report)]:
        if not report.get(field):
            raise ValueError(f"{path}: '{field}' is missing")
    if is_pack(report) and not PACK_ID_PATTERN.match(str(report["pack"])):
        raise ValueError(f"{path}: pack id '{report['pack']}' may hold letters, digits, '_' and '-' only")
    return report


def own_report_file(report):
    return {"assets": REPORT_FILE, "data": DATA_REPORT_FILE, "pack": PACK_REPORT_FILE}[kind_of(report)]


def platform_root(report):
    return f"{report['project']}/{report['platform']}"


def build_folder(report):
    """Where Unity wrote the build: builds/{buildId}/, data/{releaseId}/ or packs/{pack}/{releaseId}/."""
    if is_data(report):
        return f"{platform_root(report)}/data/{report['releaseId']}/"
    if is_pack(report):
        return f"{platform_root(report)}/{PACKS_DIR}/{report['pack']}/{report['releaseId']}/"
    return f"{platform_root(report)}/builds/{report['buildId']}/"


def version_folder(report, version):
    """assets/{version}/, data/{version}/ or packs/{pack}/{version}/."""
    root = platform_root(report)
    if is_pack(report):
        return f"{root}/{PACKS_DIR}/{report['pack']}/{version}/"
    return f"{root}/{DATA_DIR if is_data(report) else ASSETS_DIR}/{version}/"


def version_key(report, version):
    """The storage key of a version's report: its marker (present = the version exists and is complete)."""
    return version_folder(report, version) + own_report_file(report)


def version_name(stem, number):
    """{stem}.{n} (assets, data) or {n} alone (a content pack: its id is in the folder)."""
    return f"{stem}.{number}" if stem else str(number)


def stem_of(report, baseline_versions):
    """The part before ".{n}": the blueprint version (data), the app version (full build) or the baseline's app version
    (update); "" for a content pack (numbered {n} in its own folder)."""
    if is_pack(report):
        return ""
    if is_data(report):
        stem = str(report.get("dataVersion") or "")
    elif report.get("mode") == "update":
        baseline_version = baseline_versions.get(report["platform"], "")
        match = NUMBERED_PATTERN.match(baseline_version)
        if not match:
            raise ValueError(f"{report['platform']}: a content update needs the baseline's version (--baseline-versions "
                             f"'{{\"{report['platform']}\": \"0.0.1.1\"}}'), got '{baseline_version}'")
        stem = match.group(1)
    else:
        stem = str(report.get("appVersion") or "")
    if not VERSION_PATTERN.match(stem):
        raise ValueError(f"{report['platform']}: no usable version stem (app or data version) in the report, got '{stem}'")
    return stem


def first_free(exists):
    """The first n >= 1 with exists(n) False, for numbers used without gaps (doubling, then a binary search)."""
    if not exists(1):
        return 1
    low = 1
    while exists(low * 2):
        low *= 2
    high = low * 2
    while high - low > 1:
        middle = (low + high) // 2
        if exists(middle):
            low = middle
        else:
            high = middle
    return high


def allocate(storages, reports, stem):
    """The next free number for these reports (one platform, or every platform of a data release) on every storage."""
    number = 1
    for storage in storages:
        for report in reports:
            number = max(number, first_free(lambda n: storage.exists(version_key(report, version_name(stem, n)))))
    return number


def versioned(report, version, baseline_version, notes, commit_subject):
    """The report as uploaded: files moved under the version folder, plus the version fields."""
    source = build_folder(report)
    target = version_folder(report, version)
    out = dict(report)
    out["version"] = version
    if kind_of(report) == "assets":
        out["baselineVersion"] = version if report.get("mode") != "update" else baseline_version
    if notes:
        out["notes"] = notes[:NOTES_MAX]
    if commit_subject:
        out["commitSubject"] = commit_subject[:200]
    out["files"] = [dict(f, path=target + f["path"][len(source):]) if f["path"].startswith(source) else dict(f)
                    for f in report["files"]]
    return out


def publish_to(storage, report, uploaded_report, root, dry_run=False):
    """Uploads one version to one storage. Returns (uploaded, skipped)."""
    uploaded = skipped = 0
    moved = {f["path"]: g["path"] for f, g in zip(report["files"], uploaded_report["files"])}
    own = own_report_file(report)
    items = [f for f in report["files"] if not f["path"].endswith("/" + own)]
    items.sort(key=lambda f: (0 if "/bundles/" in f["path"] else 1, f["path"]))
    for item in items:
        local = Path(root) / item["path"]
        key = moved[item["path"]]
        if not local.is_file():
            raise FileNotFoundError(f"{local} (listed in the report) does not exist")
        if "/bundles/" in key and storage.exists(key, local.stat().st_size):
            skipped += 1
            continue
        if not dry_run:
            storage.put(key, local.read_bytes(), content_type(key), cache_control(key))
        uploaded += 1
    if not dry_run:
        storage.put(version_key(report, uploaded_report["version"]), json.dumps(uploaded_report, indent=2).encode(),
                    "application/json", IMMUTABLE)
    uploaded += 1
    return uploaded, skipped


def describe(report):
    if is_pack(report):
        return f"Pack {report['pack']} {report['version']} ({report['platform']}, pack schema {report.get('packSchema', '?')}, release {report['releaseId']})"
    if is_data(report):
        return f"Data {report['version']} ({report['platform']}, blueprint {report['dataVersion']}, schema {report.get('dataSchema', '?')}, release {report['releaseId']})"
    base = "" if report.get("mode") != "update" else f", for baseline {report.get('baselineVersion')}"
    return f"Assets {report['version']} ({report['platform']}, {report.get('mode', '?')}{base}, build {report['buildId']})"


def public_url(base, key):
    """A storage's public URL of a key: a base URL, or a template with {path} (Unity CCD's entry_by_path)."""
    if "{path}" in base:
        return base.replace("{path}", urllib.parse.quote(key, safe="/"))
    return f"{base.rstrip('/')}/{urllib.parse.quote(key, safe='/')}"


def register_with_hub(url, token, report, results, opener=None):
    body = json.dumps({"report": report, "storages": results}).encode()
    request = urllib.request.Request(url, data=body, method="POST", headers={
        "Authorization": f"Bearer {token}", "Content-Type": "application/json"})
    with (opener or urllib.request.urlopen)(request, timeout=60) as response:
        if response.status >= 300:
            raise RuntimeError(f"hub answered {response.status}")


def parse_json_env(name, default):
    raw = (os.environ.get(name) or "").strip()
    if not raw:
        return default
    try:
        return json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ValueError(f"{name} is not valid JSON ({exc.msg})")


def run_publish(args, opener=None):
    targets = json.loads(args.targets) if args.targets else parse_json_env("CONTENT_TARGETS", [])
    if not targets:
        error("No storage: set CONTENT_TARGETS (a JSON list) or pass --targets.")
        return 1
    for target in targets:
        if not isinstance(target, dict) or not target.get("id"):
            raise ValueError("every CONTENT_TARGETS entry needs an 'id'")
    only = {s.strip() for s in (args.only or "").split(",") if s.strip()}
    if only:
        unknown = sorted(only - {t["id"] for t in targets})
        if unknown:
            error(f"--only names storages that are not in CONTENT_TARGETS: {', '.join(unknown)}")
            return 1
        targets = [t for t in targets if t["id"] in only]
    credentials = parse_json_env(args.credentials_env, {})
    baseline_versions = json.loads(args.baseline_versions) if args.baseline_versions else {}
    if not isinstance(baseline_versions, dict):
        raise ValueError("--baseline-versions must be a JSON object {platform: version}")

    if args.report:
        reports = [Path(args.report)]
    else:
        reports = (sorted(Path(args.root).glob(f"*/*/builds/*/{REPORT_FILE}")) + sorted(Path(args.root).glob(f"*/*/data/*/{DATA_REPORT_FILE}"))
                   + sorted(Path(args.root).glob(f"*/*/{PACKS_DIR}/*/*/{PACK_REPORT_FILE}")))
    if not reports:
        error(f"No {REPORT_FILE}, {DATA_REPORT_FILE} or {PACK_REPORT_FILE} under {args.root}: was remote content built (Remote delivery)?")
        return 1
    loaded = [(path, load_report(path)) for path in reports]
    storages = [(target, make_storage(target, credentials, opener)) for target in targets]

    # Versions: one number per (platform, stem) for assets; one for every platform of a data release or of a content
    # pack (per pack). A storage that
    # cannot be read here is left out of this publish (and reported failed): the others still get the version.
    unreachable = {}

    def reachable():
        return [storage for target, storage in storages if target["id"] not in unreachable]

    def number_for(group, stem):
        number = 1
        for target, storage in storages:
            if target["id"] in unreachable:
                continue
            try:
                number = max(number, allocate([storage], group, stem))
            except Exception as exc:
                unreachable[target["id"]] = str(exc)
                error(f"Storage '{target['id']}' could not be read to number the version: {exc}")
        return number

    versions = {}
    for report in (r for _, r in loaded if kind_of(r) == "assets"):
        stem = stem_of(report, baseline_versions)
        versions[id(report)] = version_name(stem, number_for([report], stem))
    shared = {}   # one number for every platform: data by blueprint version, packs by pack id
    for report in (r for _, r in loaded if kind_of(r) != "assets"):
        key = (kind_of(report), report.get("pack") or stem_of(report, baseline_versions))
        shared.setdefault(key, []).append(report)
    for (kind, name), group in sorted(shared.items()):
        stem = "" if kind == "pack" else name
        number = number_for(group, stem)
        for report in group:
            versions[id(report)] = version_name(stem, number)
    if not reachable():
        error("No storage could be read: nothing was published.")
        return 1

    notes = (args.notes or "").strip()
    commit_subject = (args.commit_subject or "").strip()
    failed = False
    outputs = {}
    for report_path, report in loaded:
        uploaded_report = versioned(report, versions[id(report)], baseline_versions.get(report["platform"], ""), notes, commit_subject)
        kind = kind_of(report) if not is_pack(report) else f"pack-{report['pack']}"
        outputs[f"{kind}-{report['platform']}"] = uploaded_report["version"]
        log(f"{describe(uploaded_report)}: {len(report['files'])} file(s), {report.get('totalBytes', 0) / 1048576:.1f} MB")
        results = [{"id": t["id"], "ok": False, "error": unreachable[t["id"]]} for t, _ in storages if t["id"] in unreachable]
        failed = failed or bool(unreachable)
        for target, storage in storages:
            if target["id"] in unreachable:
                continue
            try:
                uploaded, skipped = publish_to(storage, report, uploaded_report, args.root, args.dry_run)
                log(f"  {target['id']}: {uploaded} uploaded, {skipped} already there")
                results.append({"id": target["id"], "ok": True, "uploaded": uploaded, "skipped": skipped})
            except Exception as exc:  # one storage failing must not stop the others
                failed = True
                error(f"Storage '{target['id']}' failed for {uploaded_report['version']}: {exc}")
                results.append({"id": target["id"], "ok": False, "error": str(exc)})

        hub_url = args.hub_url or os.environ.get("HUB_CONTENT_REGISTER_URL", "")
        hub_token = os.environ.get(args.hub_token_env, "")
        if hub_url and not args.dry_run:
            if not hub_token:
                warn(f"Hub url set but {args.hub_token_env} is empty: the version is not registered.")
            else:
                try:
                    register_with_hub(hub_url, hub_token, uploaded_report, results, opener)
                    log("  registered with the hub")
                except Exception as exc:  # the content is published; the hub finds it again with Sync
                    warn(f"Hub registration failed: {exc}")

        summary = os.environ.get("GITHUB_STEP_SUMMARY")
        if summary:
            with open(summary, "a", encoding="utf-8") as handle:
                title = f"Pack {report['pack']}" if is_pack(report) else "Data" if is_data(report) else "Assets"
                handle.write(f"### {title} {uploaded_report['version']} ({report['platform']})\n\n"
                             f"{notes or commit_subject}\n\n| Storage | Result |\n|---|---|\n")
                for r in results:
                    handle.write(f"| {r['id']} | {'ok, ' + str(r.get('uploaded')) + ' uploaded' if r['ok'] else 'FAILED: ' + r.get('error', '')} |\n")
                handle.write("\nServe it from Sparkore Hub > Content > Releases.\n\n")

    if args.github_output:
        with open(args.github_output, "a", encoding="utf-8") as handle:
            handle.write(f"versions={json.dumps(outputs, separators=(',', ':'))}\n")
    return 1 if failed else 0


def run_fetch_state(args, opener=None):
    """Downloads a baseline's addressables_content_state.bin from a public storage URL (needs no secret)."""
    url = args.url
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    try:
        with (opener or urllib.request.urlopen)(urllib.request.Request(url), timeout=120) as response:
            out.write_bytes(response.read())
    except Exception as exc:
        error(f"Could not download the content state from {url}: {exc}")
        return 1
    log(f"Content state -> {out} ({out.stat().st_size} bytes)")
    return 0


def read_public_json(url, opener=None):
    """A JSON file from a public storage URL, or None when it does not exist (404)."""
    try:
        with (opener or urllib.request.urlopen)(urllib.request.Request(url), timeout=60) as response:
            return json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return None
        raise


def run_resolve_baseline(args, opener=None):
    """Turns an app version, or an assets version of a full build, into the baseline of a content update."""
    wanted = (args.app_version or "").strip()
    report_url = lambda version: public_url(args.base_url, version_folder({"project": args.project, "platform": args.platform}, version) + REPORT_FILE)
    if not VERSION_PATTERN.match(wanted):
        error(f"'{wanted}' is not an app version (like 0.0.1) or an assets version (like 0.0.1.1).")
        return 1
    seen = {}

    def report_of(version):
        if version not in seen:
            seen[version] = read_public_json(report_url(version), opener)
        return seen[version]

    try:
        # An app version first: its last full build. "0.0.1" is read as app 0.0.1, never as assets 0.0.1 of app 0.0.
        last = first_free(lambda n: report_of(f"{wanted}.{n}") is not None) - 1
        report = next((report_of(f"{wanted}.{n}") for n in range(last, 0, -1) if report_of(f"{wanted}.{n}").get("mode") == "full"), None)
        if report is None and NUMBERED_PATTERN.match(wanted) and report_of(wanted) is not None:
            report = report_of(wanted)
            if report.get("mode") != "full":
                error(f"Assets {wanted} on {args.platform} is a content update, not a baseline: name its app version or its full build.")
                return 1
    except Exception as exc:
        error(f"Could not read the assets versions of {args.platform}: {exc}")
        return 1
    if report is None:
        error(f"No baseline for {wanted} on {args.platform}: a baseline is published with its player "
              "(Build / Development or Release with remote content).")
        return 1
    version = str(report.get("version") or "")
    baseline = str(report.get("buildId") or "")
    if not NUMBERED_PATTERN.match(version) or not baseline:
        error(f"The report of {wanted} on {args.platform} has no version or build id.")
        return 1
    state = public_url(args.base_url, version_folder({"project": args.project, "platform": args.platform}, version) + STATE_FILE)
    log(f"{args.platform}: baseline {version} (build {baseline})")
    lines = f"baseline={baseline}\nbaseline-version={version}\nstate-url={state}\n"
    if args.github_output:
        with open(args.github_output, "a", encoding="utf-8") as handle:
            handle.write(lines)
    else:
        sys.stdout.write(lines)
    return 0


def main(argv=None, opener=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[1])
    sub = parser.add_subparsers(dest="command", required=True)

    publish = sub.add_parser("publish", help="upload content builds to the storages")
    publish.add_argument("--root", required=True, help="the ServerData folder (holds {project}/{platform}/...)")
    publish.add_argument("--report", help="one content-build.json (default: every report under --root)")
    publish.add_argument("--targets", help="storage list JSON (default: CONTENT_TARGETS)")
    publish.add_argument("--only", help="comma-separated storage ids to publish to")
    publish.add_argument("--credentials-env", default="CONTENT_STORAGE_CREDENTIALS")
    publish.add_argument("--baseline-versions", default="", help='content updates: JSON {platform: baseline assets version}, e.g. {"Android": "0.0.1.1"}')
    publish.add_argument("--notes", default="", help="release notes stored in each uploaded report")
    publish.add_argument("--commit-subject", default="", help="subject of the built commit, stored in each uploaded report")
    publish.add_argument("--github-output", default="", help="append versions={kind-platform: version} here")
    publish.add_argument("--hub-url", default="", help="hub endpoint that registers builds (default: HUB_CONTENT_REGISTER_URL)")
    publish.add_argument("--hub-token-env", default="HUB_TOKEN")
    publish.add_argument("--dry-run", action="store_true")

    fetch = sub.add_parser("fetch-state", help="download a baseline's content state file")
    fetch.add_argument("--url", required=True)
    fetch.add_argument("--out", required=True)

    resolve = sub.add_parser("resolve-baseline", help="find the baseline of an app version (its last full build)")
    resolve.add_argument("--base-url", required=True, help="public base URL of the primary storage, or a {path} template")
    resolve.add_argument("--project", required=True)
    resolve.add_argument("--platform", required=True)
    resolve.add_argument("--app-version", required=True, help="an app version (its last full build) or the assets version of a full build")
    resolve.add_argument("--github-output", default="", help="append baseline=, baseline-version= and state-url= here (default: stdout)")

    args = parser.parse_args(argv)
    try:
        if args.command == "publish":
            return run_publish(args, opener)
        if args.command == "resolve-baseline":
            return run_resolve_baseline(args, opener)
        return run_fetch_state(args, opener)
    except ValueError as exc:
        error(str(exc))
        return 1


if __name__ == "__main__":
    sys.exit(main())
