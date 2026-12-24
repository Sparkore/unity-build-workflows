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

In Discord: a thread for the build with the build itself, the summary, then one message per test, the failed ones first, with its time, FPS, memory, last steps, errors, pictures and log. The summary says what broke (step, device, line of code, who is called) with the picture of that moment, what passed but was odd (`Warn` of the bot, e.g. a tap that got lost), what passed, and which device played which plans. A crash or a hang adds the device's log. The summary is also on the run's page. Nothing is stored in GitHub artifacts or caches.

**Several devices** are played at the same time and give one report. The plans of the suite wait in one queue; a device that is free takes the next. So each plan is played once, on one device, and two devices take about half the time; they do not repeat each other's tests. A device that is lost gives its plan back to the queue. When the queue is empty `qa.py` writes one `suite.json` with all plans, their device and their time, and the report is made from it. Put the longest plan first in `qa.json`.

A red QA job means that a test failed. The build was delivered before and does not change.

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

Only when somebody has to look: a test failed, or a figure got worse. A clean build gets a tick on CI's build message (the bot needs Add Reactions for it) and its summary on the run's page. `"qa": {"report": "always"}` in `.github/discord.json` brings back a thread for every build.

**Suspicious** (`scripts/qa/find_suspects.py`) means worse than the median of the last builds, same test, same device, from the 6th build on:

| Metric | Reported when | Builds in a row |
|---|---|---|
| `size` APK | +5% and 5 MB | 1 |
| `fps` average of a test | -15% and 5 fps | 2 |
| `hitches` frames over 100 ms | +50% and 5 | 2 |
| `memory` Unity's, at the end of a test | +10% and 30 MB | 1 |
| `load` from launch to the Home | +30% and 4 s | 2 |
| `heat` battery | +15% and 4 °C, or over 43 °C | 1 |

Change them in the project's `qa.json`: `"suspects": { "size": { "percent": 3, "max": 180 }, "hitches": false }`. A change is reported once, then it is the new normal. The history is `_qa-history` in the runner's work folder; deleting it starts again.

An emulator shows changes of frame rate, not what a phone reaches, and its temperature never changes. Heat needs a phone. Battery drain is not measured: a phone on USB is charging.

## Release builds

A store build has no debug code, so the bot cannot play it. Build the same commit once more as a development APK and give that to `qa-android.yml`.
