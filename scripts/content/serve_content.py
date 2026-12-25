#!/usr/bin/env python3
"""Asks Sparkore Hub to serve the content versions this run published, in dev or staging (serve-content.yml).

The hub checks each version, records the change and publishes it to Firebase Remote Config. It keeps a newer version that is
already served, and a line someone set to the copy in the app. Exit 1 when a version could not be served.

Environment: HUB_URL (HUB_CONTENT_REGISTER_URL), HUB_TOKEN, SERVE_ENV (dev | staging), VERSIONS (the `versions` output of
publish-content.yml: {"assets-Android": "0.11", "data-iOS": "0.0.2.4"}), MORE_VERSIONS (optional, the same).
"""
import json
import os
import sys
import urllib.error
import urllib.request

# The proxy in front of the hub refuses Python's default client name.
USER_AGENT = "unity-build-workflows"


def parse_versions(*raws):
    out = []
    for key, version in sorted({key: version for raw in raws if raw for key, version in json.loads(raw).items()}.items()):
        kind, _, platform = key.partition("-")
        out.append({"kind": kind, "platform": platform, "version": version})
    return out


def request_serve(url, token, env, versions, opener=urllib.request.urlopen):
    body = json.dumps({"serve": {"env": env, "versions": versions}}).encode()
    request = urllib.request.Request(url, data=body, method="POST", headers={
        "Authorization": f"Bearer {token}", "Content-Type": "application/json", "User-Agent": USER_AGENT})
    try:
        with opener(request, timeout=60) as response:
            return json.loads(response.read())["data"]["results"]
    except urllib.error.HTTPError as exc:
        answer = " ".join(exc.read(300).decode("utf-8", "replace").split())
        raise RuntimeError(f"the hub answered {exc.code}: {answer}") from exc


def report(env, results):
    """Markdown for the run summary, and whether every version is served or kept on purpose."""
    lines = [f"### Served in {env}", "", "| Content | Version | Result |", "|---|---|---|"]
    ok = True
    for r in results:
        before = r.get("before") or "the copy in the app"
        text = {"served": f"served (before: {before})", "unchanged": "served already"}.get(r["status"])
        if text is None:
            text = f"{r['status']}: {r.get('message') or r.get('reason') or 'no reason given'}"
        ok = ok and r["status"] != "refused"
        lines.append(f"| {r['kind']} {r['platform']} | {r['version']} | {text} |")
    return "\n".join(lines) + "\n", ok


def main():
    env = os.environ["SERVE_ENV"]
    url, token = os.environ.get("HUB_URL", ""), os.environ.get("HUB_TOKEN", "")
    if not url or not token:
        print("::error::HUB_CONTENT_REGISTER_URL or HUB_TOKEN is not set: pick the version in Sparkore Hub > Content > Releases.")
        return 1
    try:
        results = request_serve(url, token, env, parse_versions(os.environ["VERSIONS"], os.environ.get("MORE_VERSIONS", "")))
    except Exception as exc:  # the content is published either way
        print(f"::error::Not served in {env}: {exc}. The versions are published: pick them in Sparkore Hub > Content > Releases.")
        return 1
    text, ok = report(env, results)
    print(text)
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as handle:
            handle.write(text)
    if not ok:
        print(f"::error::The hub refused a version for {env} (see the table).")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
