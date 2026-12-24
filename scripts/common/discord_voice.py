#!/usr/bin/env python3
"""What the notifications say besides the facts: a short line in the team's tone, and who is called to look.

Both come from the project's `.github/discord.json`, next to `threads` (docs/DISCORD_NOTIFICATIONS.md):

    {
      "voice":  { "style": "fun", "language": "vi", "lines": { "pass": ["..."] } },
      "people": { "<github login>": "<discord user id>", "designers": "role:<discord role id>" },
      "owners": { "build": ["<name in people>"], "*": ["..."], "<test id>": ["..."] },
      "rules":  [ { "match": "<regular expression>", "who": ["<name in people>"] } ]
    }

style     fun | plain (default: plain, no line at all). language: vi | en (default en).
lines     the project's own lines for an event; they replace the built-in ones of that event.
people    a name to a Discord user ID or `role:<id>`. Use GitHub logins, so the author of a commit is found.
owners    who is called when something fails: a test id, `build`, a metric of find_suspects.py (`size`, `fps`...), or `*` for everything else.
rules     who is called by what the error says; the first rule that matches wins over `owners`. The same test can fail for a missing
          sprite today and for a null reference tomorrow.

Nobody is called when things pass. IDs are not secrets. A broken file never fails a run.

As a command it prints the line for a build notification:
    discord_voice.py --config .github/discord.json --event build_failed --login someone --seed 42
"""
import argparse
import json
import random
import re
import sys
from pathlib import Path

ID = re.compile(r"^(role:)?(\d{17,20})$")

LINES = {
    "vi": {
        "pass": ["Sạch bong, không một con bug nào dám ló mặt. 🧹", "Bot chơi hết bài mà không tìm được gì để méc. Hơi buồn, nhưng mừng cho team. 🥲",
                 "Xanh từ đầu tới cuối. Hôm nay về sớm được rồi đó! 🍻", "Bug xin nghỉ phép hôm nay. 🏖️", "Game mượt như bôi mỡ, bot xin phép đi ngủ. 😴"],
        "fail": ["Alo alo, có bug đang đi lạc, ai là phụ huynh ra nhận giúp! 📢", "Bot vấp té rồi, có ai đỡ dậy với. 🤕", "Tin vui: tìm ra bug trước người chơi. Tin buồn: vẫn là bug. 🐛",
                 "Hôm qua còn chạy mà… câu này bot nghe nhiều rồi nha. 👀", "Không sao, bug nào rồi cũng sẽ được fix. Trừ con này, nếu không ai chịu nhìn. 🫠"],
        "crash": ["Game vừa bay màu ngay trước mắt bot. 💥", "Đang chơi thì game tắt cái bụp. Bot thề là không bấm gì bậy. 🙈", "Crash rồi! Xin một phút mặc niệm. 🕯️"],
        "timeout": ["Bot chờ tới mọc râu mà game vẫn đứng im. 🧔", "Chờ hoài chờ mãi, pha xong ly cà phê mà chưa thấy gì. ☕"],
        "suspect": ["Chưa hẳn là bug, nhưng mùi hơi lạ lạ nha. 🕵️", "Test xanh hết mà số má cứ sai sai, ai ngó giúp với. 🤨", "Không ai làm gì sai cả, chỉ là game tự nhiên nặng hơn thôi. Tự nhiên thiệt hả? 🐘"],
        "no_device": ["Bot tới giờ làm mà không thấy máy đâu. Ai rút dây vậy? 🔌", "Không có máy nào chịu dậy đi làm hôm nay. 📵"],
        "build_failed": ["Build đổ rồi, bình tĩnh, uống miếng nước rồi vào xem log. 🥤", "Unity nói không, và Unity rất cứng đầu. 🧱", "Build tạch. Ai vừa commit thì hít một hơi thật sâu nha. 😮‍💨"],
        "build_ok": ["Bánh mới ra lò, còn nóng! 🥐", "Build xong rồi, mời cả nhà vào test. 🎮"],
    },
    "en": {
        "pass": ["Squeaky clean. Not a single bug dared to show up. 🧹", "The bot played everything and has nothing to complain about. 🥲", "Green from start to finish. Someone buy the bot a drink. 🍻"],
        "fail": ["Lost bug found, would the parents please come to the front desk. 📢", "The bot tripped over something. A little help? 🤕", "Good news: we found it before the players did. Bad news: it is still a bug. 🐛"],
        "crash": ["The game vanished right in front of the bot. 💥", "It crashed. The bot swears it touched nothing. 🙈"],
        "timeout": ["The bot waited so long that it grew a beard. 🧔"],
        "suspect": ["Not a bug yet, but it smells funny. 🕵️", "All tests are green, the numbers are not so sure. 🤨"],
        "no_device": ["The bot came to work and found no device. Who pulled the cable? 🔌"],
        "build_failed": ["The build fell over. Deep breath, then the log. 😮‍💨", "Unity said no, and Unity is stubborn. 🧱"],
        "build_ok": ["Fresh out of the oven! 🥐"],
    },
}


class Voice:
    def __init__(self, data=None):
        data = data if isinstance(data, dict) else {}

        def section(name):
            return data.get(name) if isinstance(data.get(name), dict) else {}

        voice = section("voice")
        self.is_fun = str(voice.get("style", "plain")).lower() == "fun"
        self.language = str(voice.get("language", "en")).lower()
        self.lines = dict(LINES.get(self.language, LINES["en"]))
        own = voice.get("lines")
        for event, lines in (own if isinstance(own, dict) else {}).items():
            if isinstance(lines, list) and lines:
                self.lines[event] = [str(line) for line in lines]
        self.people = {str(name).lower(): str(value).strip() for name, value in section("people").items()}
        self.owners = section("owners")
        self.rules = []
        for rule in data.get("rules") if isinstance(data.get("rules"), list) else []:
            try:
                self.rules.append((re.compile(rule["match"], re.IGNORECASE), rule["who"]))
            except (KeyError, TypeError, re.error) as error:
                print(f"::warning title=Discord config::A rule cannot be used: {rule} ({error})", file=sys.stderr)
        self.reports_always = section("qa").get("report") == "always"
        suites = section("qa").get("suites")
        self.suites = {name: one for name, one in suites.items() if isinstance(one, dict)} if isinstance(suites, dict) else {}

    @classmethod
    def load(cls, path):
        """The voice of a config file. A missing file is the plain voice; a broken one too, with a warning."""
        path = Path(path) if path else None
        if path is None or not path.is_file():
            return cls()
        try:
            return cls(json.loads(path.read_text(encoding="utf-8")))
        except (OSError, ValueError) as error:
            print(f"::warning title=Discord config::{path.name} cannot be read, nobody is called: {error}", file=sys.stderr)
            return cls()

    def line(self, event, seed=0):
        """One line for an event, '' in the plain style. The same seed gives the same line."""
        lines = self.lines.get(event) if self.is_fun else None
        return random.Random(f"{event}:{seed}").choice(lines) if lines else ""

    def reports_clean(self, suite):
        """Is a run of this suite worth a thread when nothing was found?"""
        return self.suites.get(suite, {}).get("report", "always" if self.reports_always else "") == "always"

    def readers(self, suite):
        """Discord IDs of who is called for every report of this suite, also a clean one."""
        names = self.suites.get(suite, {}).get("who", [])
        return self.ids(names if isinstance(names, list) else [names])

    def who(self, topics, logins=()):
        """Discord IDs ('123' or 'role:123') to call for failed topics, and for these GitHub logins. A topic is a test id, a metric or
        'build', or a pair of it and the text of its error."""
        names = [login for login in logins if login]
        for topic in topics:
            topic, text = topic if isinstance(topic, tuple) else (topic, "")
            entry = next((who for pattern, who in self.rules if text and pattern.search(text)), None) or self.owners.get(topic, self.owners.get("*", []))
            names += entry if isinstance(entry, list) else [entry]
        return self.ids(names)

    def ids(self, names):
        """The IDs behind these names of `people`; what is none is left out."""
        found = (self.people.get(str(name).lower(), str(name)) for name in names)
        return list(dict.fromkeys(value for value in found if ID.match(value)))


def mentions(ids):
    """(text, allowed_mentions): only these IDs can be pinged, whatever else a message contains."""
    text = " ".join(f"<@&{value[5:]}>" if value.startswith("role:") else f"<@{value}>" for value in ids)
    return text, {"parse": [], "users": [v for v in ids if not v.startswith("role:")][:100], "roles": [v[5:] for v in ids if v.startswith("role:")][:100]}


def main():
    parser = argparse.ArgumentParser(description="The line and the mentions of a build notification, as JSON")
    parser.add_argument("--config", default="")
    parser.add_argument("--event", required=True)
    parser.add_argument("--login", action="append", default=[])
    parser.add_argument("--seed", default="0")
    args = parser.parse_args()
    voice = Voice.load(args.config)
    called, allowed = mentions(voice.who(["build"], args.login) if args.event == "build_failed" else [])
    print(json.dumps({"content": " ".join(filter(None, [voice.line(args.event, args.seed), called])), "allowed_mentions": allowed}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
