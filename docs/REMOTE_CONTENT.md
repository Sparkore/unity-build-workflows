# Remote content

Ship Addressables content (asset bundles, game data) without a store update:
CI builds it per platform, uploads it to one or more storages, and the game
downloads it at start-up. The toolkit does the CI half. The game half (the
content builder, the runtime that finds and downloads content) is the
project's, e.g. the GameFoundation `RemoteContent` module, which writes the
`content-build.json` reports described below.

## Storage layout

The storage holds **versions only**. Which version each environment (dev,
staging, prod) serves is decided in a hub, which writes one small `live.json`.

```
{project}/{platform}/bundles/{bundle}                          immutable, content-hashed names shared by every version
{project}/{platform}/assets/{version}/catalog_content.*        the catalog of one assets version
{project}/{platform}/assets/{version}/content-build.json       what it holds (written last: present = complete)
{project}/{platform}/assets/{version}/addressables_content_state.bin   full builds: the state a content update needs
{project}/{platform}/data/{version}/catalog_data.*             a data version: the game data alone, in its own catalog
{project}/{platform}/data/{version}/data-build.json            what it holds (written last)
{project}/{platform}/packs/{pack}/{version}/catalog_pack.*     a content pack version: event / seasonal assets in their own catalog
{project}/{platform}/packs/{pack}/{version}/pack-build.json    what it holds (written last)
{project}/{platform}/live.json                                 written by the hub only: what each environment serves
```

### Versions

| Part | Version | Example | Numbered per |
|---|---|---|---|
| Assets | `{appVersion}.{n}` | `0.0.1.3` | platform and app version. A full build (a new baseline, built with its player) and its content updates share the count |
| Data | `{blueprintVersion}.{n}` | `0.0.1.4` | blueprint version; one release gets the same number on every platform |
| Pack | `{n}` | `3` | pack id; one release gets the same number on every platform |

**Content packs** are not tied to an app build: an assets update is built against its
baseline's content state (so it belongs to one app version), a pack is a separate
catalog that every app version can load (assets only; what it shares with the
player's groups is copied into it). Use packs for events and seasonal content.

- The number is allocated by `publish` as the first one free on every storage
  (a version's report is its marker; nothing deletes a report, so there are no
  gaps). `publish-content.yml` runs one publish per repository at a time.
- Unity still builds into `builds/{buildId}/` and `data/{releaseId}/`; the files
  are uploaded under the version folder, and the uploaded report gains
  `version`, `baselineVersion` (assets), `notes` and `commitSubject`. `buildId`
  and `releaseId` stay in it for traceability.
- **baseline**: the full build a player was built with. A content update is
  built against its content state and numbered after its app version:
  `publish_content.py resolve-baseline --base-url <public URL or {path} template>
  --project P --platform X --app-version 0.0.1` finds the last full build of app
  0.0.1 (or give the assets version of a full build, `0.0.1.1`) and prints
  `baseline=` (its build id), `baseline-version=` and `state-url=`.
- Everything is uploaded with `Cache-Control: public, max-age=31536000,
  immutable`: a version never changes. `live.json` is the hub's, with a short
  cache, so a change reaches players within a minute.

## Pipeline

| Run | Inputs of `unity-pipeline.yml` | What happens |
|---|---|---|
| Player + new baseline | `remote-content: full` (leave `build-addressables` off) | each platform job builds its content for its own target, stamps the baseline, builds the player, uploads `ServerData/` as `remote-content-<platform>` |
| Content update | `remote-content: update`, `build-addressables: true`, platform `None`, `content-platform`, `content-baseline`, `content-state-url` | the Addressables job downloads the baseline's state, builds an update for `content-platform`, uploads `remote-content-<platform>` |
| Content pack | `remote-content: pack`, `build-addressables: true`, platform `None`, `content-platform`, `content-pack-id`, `content-release-id` (`p-YYYYMMDD-HHMMSS-xxxxxx`) | the Addressables job builds the pack for `content-platform` (Unity `-contentMode pack -contentPackId <id> -contentReleaseId <id>`), uploads `remote-content-<platform>-pack-<id>` |
| Data release | `remote-content: data`, `build-addressables: true`, platform `None`, `content-platform`, `content-release-id`, optional `content-data-version` | the Addressables job builds the data release for `content-platform` (on its player's runner, like an update), uploads `remote-content-<platform>-data` (its own name: one run may build a platform's update and its data) |

A data release builds one platform per pipeline run: run it once per platform
with the same `content-release-id` (see `templates/consumer-12-content-release.yml`,
which makes the id and fans out); publishing them together gives them one data
version. The id must match `d-YYYYMMDD-HHMMSS-xxxxxx`
and the data version may hold letters, digits, `.`, `_` and `-`; anything else
stops the run before Unity starts. Unity gets `-contentMode data
-contentReleaseId <id> [-contentDataVersion <version>]` (the native lanes also
export `CONTENT_RELEASE_ID` and `CONTENT_DATA_VERSION`).

A content update runs on the runner the `content-platform` player job would get
(`runs-on-content`), not on the Addressables runner: the update must be built on the
OS the baseline was built on. A checkout on another OS has other line endings (Git
for Windows converts to CRLF), Unity hashes every text asset differently, and the
update re-ships every asset of the player's groups.

`templates/consumer-12-content-release.yml` is the one workflow a game needs for
content after its players shipped: choose `Data`, `Assets` or `Assets + Data` and
the platforms; a plan job makes the data release id, resolves each platform's
baseline from the app version and builds one matrix row per (part, platform);
every row runs `unity-pipeline.yml` on its platform's runner and one
`publish-content.yml` job numbers and uploads them all, only when every row
succeeded (a data release must exist on every platform it names), with the
run's `notes`. Serving is chosen in the hub.

Then the caller runs `publish-content.yml`, which downloads every
`remote-content-*` artifact of the run and publishes it.

With `content-mode` set, the Addressables build gets `-buildTarget` for the
platform (never the `StandaloneLinux64` default of a content-only build) and,
on every lane, the command-line arguments `-contentMode full|update` and, for an
update, `-contentBaseline <id> -contentState <path>` (the docker lane passes
them as game-ci `customParameters`). The native lanes also export
`CONTENT_MODE`, `CONTENT_BASELINE` and `CONTENT_STATE`; game-ci does not forward
the environment into its container, so a content builder that must run on both
should read the arguments. `-contentState` is relative to the project folder,
the editor's working directory.

Before the build, `ServerData/` of the project is deleted (a self-hosted runner
would otherwise upload an earlier run's content again); `project-path` must
therefore be a relative path inside the workspace. A `LinuxServer` row of a
`full` run builds as before, without content. The content target platforms are
Android, iOS, WebGL, Windows64 and Linux64.

Tip: with remote content on, set `ADDRESSABLES_*_ENABLED=false`, or the
standalone Addressables job also builds (for Linux) on every push.

## Storages: `CONTENT_TARGETS`

A repository variable, a JSON list. `kind` is `r2`, `s3` or `ccd`;
`public_base_url` is where players read the files (a prefix, or a template with
`{path}`); `priority` orders the storages players try (lowest first).

```json
[
  {"id": "r2", "kind": "r2", "account_id": "<cloudflare account id>", "bucket": "<bucket>",
   "public_base_url": "https://cdn.example.com", "priority": 0},
  {"id": "ccd", "kind": "ccd", "project_id": "<ugs project id>", "environment_id": "<environment id>",
   "bucket_id": "<bucket id>", "priority": 1,
   "public_base_url": "https://<project id>.client-api.unity3dusercontent.com/client_api/v1/environments/<environment name>/buckets/<bucket id>/entry_by_path/content/?path={path}"},
  {"id": "backup", "kind": "s3", "endpoint": "https://s3.example.com", "region": "us-east-1",
   "bucket": "<bucket>", "public_base_url": "https://backup.example.com", "priority": 2}
]
```

Credentials are one secret, `CONTENT_STORAGE_CREDENTIALS`, keyed by storage id:

```json
{"r2":  {"access_key_id": "...", "secret_access_key": "..."},
 "ccd": {"key_id": "...", "secret": "..."},
 "backup": {"access_key_id": "...", "secret_access_key": "..."}}
```

Adding a storage is a new entry in both; no workflow changes.

- **R2**: an API token with Object Read & Write on the bucket. Serve it through a
  custom domain on Cloudflare (cache hits never reach R2); `r2.dev` URLs are
  rate-limited and for testing only.
- **CCD**: a Unity Gaming Services service account with the CCD Manager role.
  Files are bucket entries addressed by path; players read the latest entries,
  so no CCD release or badge is needed.
- **S3-compatible**: any bucket reachable with SigV4 and a public URL.

## Free tiers (as of 2026)

| | Cloudflare R2 | Unity CCD |
|---|---|---|
| Storage | 10 GB-month | free |
| Traffic | egress free; 1M writes, 10M reads / month | 50 GB / month, counted on upload **and** download |

So R2 is the natural primary storage and CCD a fallback: publishing to CCD
spends its bandwidth on uploads, and players only read it when R2 fails.
Bundles already present (same hashed name) are skipped on every storage.

## Hub

`hub-url` + secret `HUB_TOKEN`: after publishing, the script POSTs
`{"report": <content-build.json>, "storages": [{"id", "ok", "uploaded", "skipped"}]}`
with `Authorization: Bearer <HUB_TOKEN>` (for a data release, `report` is its
`data-build.json`, `kind: "data"`). A failed registration is a warning; the
content is published either way.

Serving is done in the hub only: it writes `live.json` (per environment and
app version: the assets and data versions, plus data A/B rules) after checking
the players' data schema, and keeps the history for rollback. CI never changes
what players get.

## Script

```bash
python3 scripts/content/publish_content.py publish --root ServerData   [--targets '<json>'] [--only r2,ccd] [--baseline-versions '{"Android": "0.0.1.1"}']   [--notes TEXT] [--commit-subject TEXT] [--github-output FILE] [--hub-url URL] [--dry-run]
python3 scripts/content/publish_content.py resolve-baseline --base-url URL --project P --platform X --app-version 0.0.1
python3 scripts/content/publish_content.py fetch-state --url <state url> --out <file>
```

Exit 1 when any storage failed; the other storages are still published.

- A storage that cannot be read while numbering is left out of the run and
  reported failed; the others get the version.
- `--only` re-publishes to some storages; an id that is not in the list is an
  error.
- `--github-output` appends `versions={"assets-Android": "0.0.1.3", "data-Android": "0.0.1.4"}`.
- `publish-content.yml` takes `toolkit-ref` (default `v8`): pass the same ref as
  its `uses:` so the workflow and the script come from one release.
