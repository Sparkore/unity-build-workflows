# QA bot (Android)

After a build, a bot installs the APK on emulators and phones, plays it with real taps and posts the results to Discord.

```
build ──> Firebase App Distribution ──> qa-android.yml on the PC with the devices ──> Discord thread of the build
```

| Part | Where |
|---|---|
| The bot, and `qa.py` that runs suites on devices | Core, `DebugModule/QA` (its README: how to write scenarios) |
| The game's scenarios and `qa.json` (suites) | the game's repository |
| CI job, Firebase download, Discord, set-up scripts | here: `qa-android.yml`, `scripts/qa/` |

In Discord: **one report per build**, with everything to judge it by without opening a link:

| Part | What |
|---|---|
| Top | passed / total; each failure in one sentence and who is called; which tests could not run because of it; what passed but was odd |
| Stability | crashes, ANRs, hangs, errors that the game logged (and the known ones that are allowed), launches and time played |
| Performance | average FPS, the test with the lowest, the slowest 5% of frames (p95), stutters over 0.1 s, the longest one |
| Resources | the app's highest memory and Unity's part, time to the Home at the first and the next start, APK size |
| Device tiers | only when the suite has a plan for every device: a column for each device, a row for each figure ([Device tiers](#device-tiers)) |
| Tests, devices, build | passed per plan, figures per device (an emulator is named as one), version, commit, and which remote content was played (from the game's `[RemoteContent]` log line) |

The APK size has the size of the build before behind it. Another figure has "(usually 54)" behind it when at least three earlier builds played the same tests in the same environment. The report has no limits of its own: only a failed test or a [suspicious](#suspicious) figure calls somebody.

- **Nothing failed:** the report is a reply to CI's message about the build, in the thread where people take the build from.
- **A test failed:** a thread of its own (see [The Discord channel](#the-discord-channel)) with the build and the report. Then **one message for each failure**: what happened in plain words (`scripts/qa/report_words.py`, in the language of `discord.json`), what the bot was doing, its own words, and the one picture of that moment. Tests that passed get no message of their own. A crash or a hang adds the crash log or the last picture.

Discord cannot fold a message (a webhook cannot answer a button either), so what is only sometimes needed is a link to [Google Drive](#results-in-google-drive): the pictures of every step, the logs, the full report with FPS, memory and what each device played. Without Drive the log is attached to the failure. The full report is also on the run's page. Nothing is stored in GitHub artifacts or caches.

**Options:** the input `options` (`"data=sheet;speed=2"`) goes to every test of a run, over what `qa.json` says. Which keys exist is up to
the game. The figures of such a run are kept apart from those of normal runs.

**Several devices** are played at the same time and give one report. The plans of the suite wait in one queue; a device that is free takes the next. So each plan is played once, on one device, and two devices take about half the time; they do not repeat each other's tests. A device that is lost gives its plan back to the queue. When the queue is empty `qa.py` writes one `suite.json` with all plans, their device and their time, and the report is made from it. Put the longest plan first in `qa.json`.

A red QA job means that a test failed. The build was delivered before and does not change.

## Device tiers

How does the build run on a strong, a middle and a weak phone? A plan with `"each": true` in `qa.json` is played by **every** device and not
shared out, before the other plans. Emulators play it one after another, because they share the PC; phones at the same time.

```json
"suites": { "perf": [ { "name": "perf", "plan": "crowd_stress,crowd_limit", "each": true } ] },
"tiers": { "high": { "options": "fps=60" }, "mid": { "options": "fps=50" }, "low": { "options": "fps=30" } },
"metrics": { "max60": "Enemies at 60 FPS" }
```

- The variable `QA_DEVICE_TIERS` says which device belongs to which tier. The tier is part of the device's name in every report, and its
  `options` go to every test on it.
- A scenario writes its own figures with `ctx.Metric("max60", 140)` (Core); more has to be better. `metrics` has the names people read and
  the order of the rows. Such a test is left out of the average frame rate, and is compared with earlier builds by its figures.
- An emulator has the speed of the PC, whatever its settings. It is good to compare builds, and shows a lack of memory; only a real phone
  says what a tier reaches. Emulators are named under the table.
- The table is made for a phone: 34 characters with three devices. Keep a name to 17 characters, and put what rows share in front of `: `
  (`"max60": "Most enemies: 60 FPS"`): it becomes a heading. A longer name gets a line of its own.

## Set up

```bash
python scripts/qa/setup_qa.py --root <project checkout>            # what is there, what is missing, and the command that fixes it
python scripts/qa/setup_qa.py --root <project checkout> --apply --devices 127.0.0.1:16448
```

`--apply` writes `13-qa.yml` when it is missing and sets `QA_DEVICES`. It never replaces a file and never touches a secret.

### Once for the organization

Set these at organization level (**Settings > Secrets and variables > Actions**) and every new project has them.

| Name | Kind | What |
|---|---|---|
| `SUBMODULE_SSH_KEY` | secret | reads the Core repository |
| `DISCORD_BOT_TOKEN` | secret, optional | only when the build channel is not a forum, see below |
| `DISCORD_QA_CHANNEL` | variable, optional | ID of the channel for the QA threads, needs the bot. Empty = the build channel |
| `QA_DEVICES` | variable | adb serials, separated by commas. Empty = no QA |
| `QA_DEVICE_TIERS` | variable, optional | which device is which: `R5CR406P9GK=high,127.0.0.1:16448=low`, see [Device tiers](#device-tiers) |
| `QA_DRIVE_FOLDER` | variable, optional | link or ID of the Google Drive folder where every run is kept, see [below](#results-in-google-drive) |
| `QA_RUNNER` | variable, optional | labels of the PC when they are not `["self-hosted","Windows"]` |

An organization secret of a free plan does not reach private repositories: set it per repository there.

### Once for the PC

1. A self-hosted Windows runner ([SELF_HOSTED_WINDOWS_RUNNER.md](SELF_HOSTED_WINDOWS_RUNNER.md)).
2. **Emulators:** MuMu Player 12, instances for the bot only (names `QA`, `QA 2`; 1080x2400, 4 cores, 4 GB each). Google's emulator crashes Unity's arm64 code. Then, as the user who stays logged on: `powershell -File scripts/qa/setup_emulators.ps1 -Names "QA,QA 2"`. The runner service has no desktop; this lets it start and stop these emulators and nothing else. A locked screen is fine, a logged-off user is not.
3. **Phones:** USB debugging on, accept the question for the runner's account, add the serial (`adb devices`) to `QA_DEVICES`. The app and its data are removed before every suite: test phones only.

The PC does one job at a time, so a long suite holds back its builds.

### Once for the project

1. Core as a submodule, scenarios and `qa.json` with the suites `smoke` and `full` (Core's `DebugModule/README.md`, "QA bot").
2. `.github/workflows/13-qa.yml` and the `qa` job of `10-build-development.yml`, from `templates/`. Set `project-path` when the Unity project is in a subfolder.
3. Secrets `DISCORD_WEBHOOK_URL` and `FIREBASE_SERVICE_ACCOUNT_JSON`, variable `FIREBASE_APP_ID_ANDROID`. The build pipeline uses the same ones ([BUILD_DELIVERY.md](BUILD_DELIVERY.md)).
4. Tone and people to call: `voice`, `people`, `owners` in `.github/discord.json` ([DISCORD_NOTIFICATIONS.md](DISCORD_NOTIFICATIONS.md#tone-and-mentions-voice-people-owners)).

### The Discord channel

A webhook can make threads in a **forum** channel only.

| Build channel | Without `DISCORD_BOT_TOKEN` | With it |
|---|---|---|
| Forum | a thread per build | a thread per build, CI's build message is forwarded into it |
| Text | everything goes to the platform's thread (`threads` in `discord.json`) | a thread per build, CI's build message is forwarded into it |

The bot: [discord.com/developers](https://discord.com/developers/applications) > New Application > Bot > Reset Token; turn on Message Content Intent (it finds CI's message by the link in it) and invite it with `https://discord.com/oauth2/authorize?client_id=<application ID>&scope=bot&permissions=309774584896` (View Channel, Add Reactions, Create Public Threads, Send Messages, Send Messages in Threads, Read Message History, Manage Webhooks). In a private channel add the bot to the channel as well: the build channel, and the QA channel when there is one.

**QA channel:** with `DISCORD_QA_CHANNEL` the threads are made there, text or forum. The bot makes its own webhook in it, once, with its name and picture, and still forwards the build's message from the build channel.

## When there is a thread

Only when a test failed. Every other build gets its report as a reply to CI's build message; when a figure got worse, that reply calls the owners. Without the bot, or when the message is not found, the report goes to the platform's thread (`threads` in `discord.json`), else to the webhook's channel. `"qa": {"report": "always"}` in `.github/discord.json` brings back a thread for every build.

A suite can have its own rule. Tests that make figures and not only pass or fail are read every time, by the same people:

```json
"qa": { "report": "issues", "suites": { "balance": { "report": "always", "who": ["designers"] } } }
```

`who` are names of `people`; they are called in every report of the suite, also when all is fine.

**Tables:** whatever a test leaves in its plan's folder for people is posted right after the summary: the text of `*-summary.txt`, and `*.csv` and `*-findings.txt` as files.

**One workbook:** tables for designers are easier to read as one file. When the project has a `qa-report.py` next to its `qa.json`, the job calls
it after the tests with the run's folder (`python3 qa-report.py qa-out/<run>`; `openpyxl` is there). It writes an `.xlsx` into the folder of a
plan. That one becomes a Google Sheet in Drive, with a link in the Discord report, and the plan's `*.csv` are then only in `results.zip`. When the
script fails, the tables are kept one by one as before.

## Results in Google Drive

Discord is for the day, Drive for looking back. With the variable `QA_DRIVE_FOLDER` every run is kept, also a clean one, and the report on Discord links to it:

```
<QA_DRIVE_FOLDER> / Staging / Staging 1.2.0 (194) / FAIL full #57-1 / Report (Doc), one Sheet per table (or one for all of a plan, see above), a folder per failed test (pictures in order, log.txt), results.zip (everything)
```

Each environment has its folder (Development, Staging, Production). A build that is played again gets another folder next to the first; nothing is overwritten.

**Old builds** go away by themselves when `discord.json` says after how many days, per environment; one without a number is kept for good:

```json
"qa": { "keepDays": { "development": 14, "staging": 60 } }
```

After each run the environment's builds that are older go to the bin of the shared drive, where Google deletes them after 30 days, so a mistake can be undone. Only folders that the job made itself are touched (they carry a mark that nobody sees). The newest five always stay. To keep a build, put `KEEP` in the name of its folder.

Set it up once:

1. A folder in a **shared drive** (a service account has no space of its own).
2. Share it with the service account of `FIREBASE_SERVICE_ACCOUNT_JSON` (its `client_email`, ends in `iam.gserviceaccount.com`) as **Content manager**. A shared drive that is closed to people outside the organization refuses that: a manager of the drive has to allow it.
3. Turn on the **Google Drive API** in the account's Google Cloud project.
4. `gh variable set QA_DRIVE_FOLDER -R <owner/repo> -b <link of the folder>`

The account can then change everything in this folder and nothing else in the drive. When something is missing, the run has a warning with the account's e-mail; the tests and the Discord report go on.

<a id="suspicious"></a>**Suspicious** (`scripts/qa/find_suspects.py`) means worse than the median of the last builds, same test, same device, from the 6th build on:

| Metric | Reported when | Builds in a row |
|---|---|---|
| `size` APK | +5% and 5 MB over the **smallest** of the last 15 builds, from the 2nd build on | 1 |
| `fps` average of a test | -15% and 5 fps | 2 |
| `hitches` frames over 100 ms | +50% and 5 | 2 |
| `memory` Unity's, at the end of a test | +10% and 30 MB | 1 |
| `load` from launch to the Home | +30% and 4 s | 2 |
| `heat` battery | +15% and 4 °C, or over 43 °C | 1 |

Change them in the project's `qa.json`: `"suspects": { "size": { "percent": 3, "max": 180 }, "hitches": false }`. A change is reported once, then it is the new normal. The history is `_qa-history` in the runner's work folder; deleting it starts again.

An emulator shows changes of frame rate, not what a phone reaches, and its temperature never changes. Heat needs a phone. Battery drain is not measured: a phone on USB is charging.

## Release builds

A store build has no debug code, so the bot cannot play it. Build the same commit once more as a development APK and give that to `qa-android.yml`.
