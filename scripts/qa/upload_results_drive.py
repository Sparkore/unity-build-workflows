#!/usr/bin/env python3
"""Keeps a suite's results in Google Drive, to look at them long after the build: a folder for the environment (Development, Staging,
Production), in it one for the build, in that one for each run with the report (Google Doc), every table of the tests (Google Sheet; one with
all of them when the project's qa-report.py made a workbook), a folder for each failed test with its pictures in order and its log, and
results.zip with everything (logs, pictures, tables).

  upload_results_drive.py --results qa-out/<run> --build build.json --folder <ID or link> --title Development --run 12-1
                          [--environment staging] [--config .github/discord.json]

Environment: FIREBASE_SERVICE_ACCOUNT_JSON, the service account of the builds. Its e-mail needs the role Content manager or Contributor in
the folder, and the Google Drive API has to be on in its Google Cloud project. A folder of a shared drive: a service account has no space of its own.
Writes drive.json ({"url": ..., "cases": {"plan/test": link}, "sheets": {"plan": {"workbook": link}}}) into the results; post_results_discord.py links to it. A failed upload is a warning, never a failed job.

Then it tidies up the environment's folder: builds older than `qa.keepDays` of the config ({"development": 14, "staging": 60}) go to the bin
of the drive, where Google deletes them after 30 days. An environment without a number is kept for good. Only folders that this script made
are looked at, the newest KEEP_NEWEST always stay, and so does a folder with KEEP in its name.
"""
import argparse, datetime, json, os, sys, tempfile, time, urllib.error, urllib.parse, urllib.request, zipfile
from pathlib import Path

from fetch_firebase_build import access_token
from post_results_discord import MOST_FAILURES, failures_of, log_of, step_summary, summary_message, tables_of

API = "https://www.googleapis.com/drive/v3/files"
UPLOAD = "https://www.googleapis.com/upload/drive/v3/files"
SCOPE = "https://www.googleapis.com/auth/drive"
KEEP_NEWEST = 5      # builds of an environment that stay, however old
OURS = {"qaResults": "build"}   # a mark on the folders of builds that only this account's project sees: nothing else is ever tidied up
MOST_PICTURES = 40   # of one failed test: the last ones, each is an upload
FOLDER, DOC, SHEET = (f"application/vnd.google-apps.{kind}" for kind in ("folder", "document", "spreadsheet"))

TABLES = {".csv": "text/csv", ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"}


class DriveError(Exception):
    pass


def folder_id(text):
    """The ID of a folder, also from its link."""
    return urllib.parse.urlparse(text.strip()).path.rstrip("/").split("/")[-1]


class Drive:
    def __init__(self, token):
        self.token = token

    def request(self, method, url, body=None, headers=None):
        """(headers, JSON) of the answer. Waits when Google says that it is too fast or busy."""
        for attempt in range(5):
            try:
                request = urllib.request.Request(url, body, {"Authorization": f"Bearer {self.token}", **(headers or {})}, method=method)
                with urllib.request.urlopen(request, timeout=600) as answer:
                    text = answer.read()
                    return answer.headers, json.loads(text) if text else {}
            except urllib.error.HTTPError as error:
                text = error.read().decode("utf-8", "replace")
                if attempt < 4 and (error.code == 429 or error.code >= 500 or "ateLimitExceeded" in text):
                    time.sleep(2 ** attempt)
                    continue
                raise DriveError(f"Google Drive answered {error.code}: {text[:300]}")
            except urllib.error.URLError as error:
                if attempt == 4:
                    raise DriveError(str(error.reason))
                time.sleep(2 ** attempt)

    def folder(self, name, parent, mark=None):
        """The folder with this name in the parent, made when it is not there: (ID, link)."""
        quoted = name.replace("\\", "\\\\").replace("'", "\\'")
        query = urllib.parse.urlencode({"q": f"name = '{quoted}' and '{parent}' in parents and mimeType = '{FOLDER}' and trashed = false", "fields": "files(id,webViewLink)",
                                        "supportsAllDrives": "true", "includeItemsFromAllDrives": "true"})
        _, found = self.request("GET", f"{API}?{query}")
        if found.get("files"):
            return found["files"][0]["id"], found["files"][0]["webViewLink"]
        _, made = self.request("POST", f"{API}?supportsAllDrives=true&fields=id,webViewLink", json.dumps({"name": name, "parents": [parent], "mimeType": FOLDER, **({"appProperties": mark} if mark else {})}).encode(), {"Content-Type": "application/json"})
        return made["id"], made["webViewLink"]

    def old_builds(self, parent, before):
        """Folders of builds in the parent made before that time, without the newest and those to keep: [(ID, name)], oldest last."""
        (key, value), = OURS.items()
        found, page = [], ""
        while True:
            query = {"q": f"'{parent}' in parents and mimeType = '{FOLDER}' and trashed = false and appProperties has {{ key='{key}' and value='{value}' }}",
                     "fields": "nextPageToken,files(id,name,createdTime)", "pageSize": "200", "supportsAllDrives": "true", "includeItemsFromAllDrives": "true"}
            _, answer = self.request("GET", f"{API}?{urllib.parse.urlencode({**query, **({'pageToken': page} if page else {})})}")
            found += answer.get("files", [])
            page = answer.get("nextPageToken")
            if not page:
                break
        found.sort(key=lambda one: one["createdTime"], reverse=True)
        return [(one["id"], one["name"]) for one in found[KEEP_NEWEST:] if "KEEP" not in one["name"] and datetime.datetime.fromisoformat(one["createdTime"].replace("Z", "+00:00")) < before]

    def bin(self, key):
        self.request("PATCH", f"{API}/{key}?supportsAllDrives=true", json.dumps({"trashed": True}).encode(), {"Content-Type": "application/json"})

    def upload(self, name, parent, data, kind, becomes=None):
        """Google turns a text into a Doc and a table into a Sheet when `becomes` says so. Returns its link."""
        about = {"name": name, "parents": [parent], **({"mimeType": becomes} if becomes else {})}
        headers, _ = self.request("POST", f"{UPLOAD}?uploadType=resumable&supportsAllDrives=true&fields=id,webViewLink", json.dumps(about).encode(),
                                  {"Content-Type": "application/json; charset=UTF-8", "X-Upload-Content-Type": kind, "X-Upload-Content-Length": str(len(data))})
        _, made = self.request("PUT", headers["Location"], data, {"Content-Type": kind})
        return made.get("webViewLink", "")


def pack(results):
    """Everything of the run as one zip."""
    with tempfile.TemporaryDirectory() as place:
        path = Path(place) / "results.zip"
        with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as archive:
            for file in sorted(results.rglob("*")):
                if file.is_file():
                    archive.write(file, file.relative_to(results).as_posix())
        return path.read_bytes()


def report(suite, results, build, title, run_url):
    """The summary of the run as Markdown, then what the tests say about their tables."""
    lines = [f"# {title} {build.get('version', '')} ({build.get('build', '?')})", "", build.get("notes") or "", "", step_summary(summary_message(suite, run_url, folder=results, build=build))]
    for plan in suite["plans"]:
        text, _ = tables_of(results / plan["name"])
        if text:
            lines += [f"### {plan['name']}", "", text.replace("\n", "  \n"), ""]
    return "\n".join([*lines, f"[CI run]({run_url})" if run_url else ""])


def environment_folder(drive, args):
    """Where the builds of this environment are; the folder itself when none is named."""
    top = folder_id(args.folder)
    return drive.folder(args.environment.capitalize(), top)[0] if args.environment else top


def tidy_up(drive, args):
    """Old builds of this environment go to the drive's bin. Returns their names."""
    try:
        days = json.loads(args.config.read_text(encoding="utf-8"))["qa"]["keepDays"][args.environment]
    except (AttributeError, OSError, ValueError, KeyError, TypeError):
        return []
    if not isinstance(days, int) or isinstance(days, bool) or days < 1:
        print(f"::warning title=QA results are kept::qa.keepDays of {args.environment} has to be a number of days, not {days!r}")
        return []
    old = drive.old_builds(environment_folder(drive, args), datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(days=days))
    for key, name in old:
        drive.bin(key)
        print(f"To the bin, older than {days} days: {name}")
    return [name for _, name in old]


def store(drive, args, suite, build):
    """Uploads the run. Returns the link of its folder and those of the failed tests."""
    parent, _ = drive.folder(f"{args.title} {build.get('version', '')} ({build.get('build', '?')})", environment_folder(drive, args), OURS)
    place, url = drive.folder(f"{'PASS' if suite['passed'] else 'FAIL'} {suite['suite']} #{args.run}", parent)
    drive.upload("Report", place, report(suite, args.results, build, args.title, args.run_url).encode(), "text/markdown", DOC)
    sheets = {}
    for plan in suite["plans"]:
        for path in tables_of(args.results / plan["name"])[1]:
            if path.suffix in TABLES:
                link = drive.upload(path.stem, place, path.read_bytes(), TABLES[path.suffix], SHEET)
                if path.suffix == ".xlsx" and link:
                    sheets.setdefault(plan["name"], {})[path.stem] = link
        for path in sorted((args.results / plan["name"]).glob("crash-*.txt")):
            drive.upload(f"{plan['name']} - {path.name}", place, path.read_bytes(), "text/plain")
    drive.upload("results.zip", place, pack(args.results), "application/zip")
    cases = {}
    try:
        for plan, case in failures_of(suite)[:MOST_FAILURES]:
            folder, link = drive.folder(f"{plan['name']} - {case['id']}", place)
            drive.upload("log.txt", folder, log_of(case), "text/plain")
            for name in list(dict.fromkeys(case.get("screenshots") or []))[-MOST_PICTURES:]:
                path = args.results / plan["name"] / Path(name).name
                if path.is_file():
                    drive.upload(path.name, folder, path.read_bytes(), "image/png" if path.suffix == ".png" else "image/jpeg")
            cases[f"{plan['name']}/{case['id']}"] = link
    except DriveError as error:
        print(f"::warning title=QA pictures not in Drive::They are in results.zip. {error}")
    return {"url": url, "cases": cases, "sheets": sheets}


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--results", type=Path, required=True, help="folder with suite.json")
    parser.add_argument("--build", type=Path, help="build.json of fetch_firebase_build.py")
    parser.add_argument("--folder", required=True, help="ID or link of the folder in Drive")
    parser.add_argument("--title", default="Build")
    parser.add_argument("--run", default="1", help="tells the runs of one build apart")
    parser.add_argument("--run-url", default="")
    parser.add_argument("--environment", default="", help="development, staging or production: a folder for each")
    parser.add_argument("--config", type=Path, help="the project's discord.json, for qa.keepDays")
    args = parser.parse_args()

    if not (args.results / "suite.json").is_file():
        print("No suite.json: nothing to keep")
        return 0
    suite = json.loads((args.results / "suite.json").read_text(encoding="utf-8"))
    build = json.loads(args.build.read_text(encoding="utf-8")) if args.build and args.build.is_file() else {}
    account = json.loads(os.environ["FIREBASE_SERVICE_ACCOUNT_JSON"])
    try:
        drive = Drive(access_token(account, SCOPE))
        kept = store(drive, args, suite, build)
    except (DriveError, OSError) as error:
        print(f"::warning title=QA results not in Drive::Share the folder of QA_DRIVE_FOLDER with {account.get('client_email')} (Content manager), and turn on the Google Drive API in the project {account.get('project_id')}. {error}")
        return 0
    (args.results / "drive.json").write_text(json.dumps(kept), encoding="utf-8")
    print(f"In Drive: {kept['url']}")
    try:
        tidy_up(drive, args)
    except (DriveError, OSError) as error:
        print(f"::warning title=Old QA results not tidied up::{error}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
