#!/usr/bin/env python3
"""Downloads an Android build from Firebase App Distribution, where CI delivers it.

  fetch_firebase_build.py --build 178 --out build.apk --info build.json      # without --build: the newest one

Environment: FIREBASE_SERVICE_ACCOUNT_JSON (role Firebase App Distribution Admin or Viewer), FIREBASE_APP_ID.
Needs openssl (Git for Windows has it) to sign the login; otherwise only the Python standard library.
"""
import argparse, base64, json, os, shutil, subprocess, sys, tempfile, time, urllib.error, urllib.parse, urllib.request
from pathlib import Path

API = "https://firebaseappdistribution.googleapis.com/v1"


def encode(data):
    return base64.urlsafe_b64encode(data).rstrip(b"=")


def openssl():
    found = shutil.which("openssl") or next((path for path in (r"C:\Program Files\Git\usr\bin\openssl.exe", r"C:\Program Files\Git\mingw64\bin\openssl.exe") if Path(path).is_file()), None)
    if not found:
        raise SystemExit("openssl not found")
    return found


def access_token(account, scope="https://www.googleapis.com/auth/cloud-platform"):
    """Google's login of a service account: a signed statement is exchanged for a token of one hour."""
    now = int(time.time())
    claims = {"iss": account["client_email"], "scope": scope, "aud": account["token_uri"], "iat": now, "exp": now + 3600}
    text = encode(b'{"alg":"RS256","typ":"JWT"}') + b"." + encode(json.dumps(claims).encode())
    handle, key = tempfile.mkstemp()
    try:
        with os.fdopen(handle, "w") as file:
            file.write(account["private_key"])
        signature = subprocess.run([openssl(), "dgst", "-sha256", "-sign", key], input=text, capture_output=True, check=True).stdout
    finally:
        os.remove(key)
    form = urllib.parse.urlencode({"grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer", "assertion": (text + b"." + encode(signature)).decode()}).encode()
    with urllib.request.urlopen(account["token_uri"], form, timeout=60) as answer:
        return json.load(answer)["access_token"]


def find_release(token, app_id, build):
    """The newest release, or the newest with this build number."""
    page = ""
    for _ in range(10):
        query = urllib.parse.urlencode({"pageSize": 100, "orderBy": "createTime desc", "pageToken": page})
        request = urllib.request.Request(f"{API}/projects/{app_id.split(':')[1]}/apps/{app_id}/releases?{query}", headers={"Authorization": f"Bearer {token}"})
        with urllib.request.urlopen(request, timeout=60) as answer:
            data = json.load(answer)
        for release in data.get("releases", []):
            if not build or release.get("buildVersion") == build:
                return release
        page = data.get("nextPageToken", "")
        if not page:
            break
    raise SystemExit(f"Firebase has no release {build or ''} of this app")


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--build", default="", help="build number (Android versionCode)")
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--info", type=Path, help="where to write version and links, for post_results_discord.py")
    args = parser.parse_args()

    account = json.loads(os.environ["FIREBASE_SERVICE_ACCOUNT_JSON"])
    try:
        release = find_release(access_token(account), os.environ["FIREBASE_APP_ID"], args.build.strip())
        with urllib.request.urlopen(release["binaryDownloadUri"], timeout=120) as source, open(args.out, "wb") as target:
            shutil.copyfileobj(source, target, 1 << 20)
    except urllib.error.HTTPError as error:
        raise SystemExit(f"Firebase answered {error.code}: {error.read().decode('utf-8', 'replace')[:400]}")
    size = args.out.stat().st_size
    print(f"{release.get('displayVersion')} ({release.get('buildVersion')}), {size >> 20} MB, made {release.get('createTime')}")
    if args.info:
        args.info.write_text(json.dumps({"version": release.get("displayVersion"), "build": release.get("buildVersion"), "notes": release.get("releaseNotes", {}).get("text", ""), "sizeMb": size >> 20,
                                         "testers": release.get("testingUri"), "download": release["binaryDownloadUri"]}, indent=1), encoding="utf-8")
    # An app bundle cannot be installed by adb.
    with open(args.out, "rb") as file:
        if file.read(2) != b"PK":
            raise SystemExit("The download is not an APK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
