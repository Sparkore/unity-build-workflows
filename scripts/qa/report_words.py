"""The words of the QA report on Discord, and what the bot's messages mean in plain language. Used by post_results_discord.py.

The bot says what it saw ("Could not tap X: it is covered by Y"), which is right for who fixes it and hard to read for everybody else.
explain() turns the messages it knows into a sentence; one it does not know stays as it is.
"""
import re

WORDS = {
    "en": {
        "passed": "{passed}/{total} passed", "failures": "{count} to fix", "suspicious": "suspicious", "before": "before that", "step": "Doing", "after": "after {time}", "raw": "The bot's words",
        "not_run": "Did not run", "odd": "Passed, but look at", "all": "Pictures, logs and the full report", "steps": "Pictures of every step and the log", "ci": "CI run", "content": "Played with",
        "more": "and {count} more, see the full report", "errors": "Errors in the game", "built_in": "the copy in the app", "assets": "assets", "data": "data", "report": "Full report",
        "stability": "Stability", "stable": "No crash, ANR, hang or error", "crashes": "Crash", "anrs": "ANR", "hangs": "Hang", "game_errors": "Errors logged", "known": "known", "played": "{launches} launches, {time} of play", "usual": "usually", "before": "build before",
        "performance": "Performance", "average": "on average", "lowest": "Lowest", "p95": "Slow frames (p95)", "hitches": "Stutters over 0.1 s", "worst": "Longest stutter",
        "resources": "Resources", "memory": "Memory, highest", "unity": "of it Unity", "load": "First start to Home", "reload": "Next start to Home", "size": "APK",
        "tests": "Tests", "devices": "Devices", "emulator": "Emulator", "emulator_note": "Measured on emulators: good to compare builds, not what a phone reaches.", "build": "Build",
        "crash_cause": "Crash", "tiers": "Device tiers", "tier_note": "{names}: emulator, to compare builds and not phones.", "play": "Normal play", "play_hitches": "Stutters >0.1 s", "device": "Device", "load_s": "To Home, s", "memory_mb": "Memory, MB", "heat_c": "Battery, °C",
    },
    "vi": {
        "passed": "{passed}/{total} bài đạt", "failures": "{count} lỗi cần xem", "suspicious": "có số liệu lạ", "before": "Trước đó", "step": "Đang làm", "after": "sau {time}", "raw": "Nguyên văn",
        "not_run": "Chưa chạy được", "odd": "Đạt, nhưng cần để ý", "all": "Ảnh, log và báo cáo đầy đủ", "steps": "Ảnh từng bước và log", "ci": "Trang CI", "content": "Bản đã test",
        "more": "và {count} lỗi nữa, xem trong báo cáo đầy đủ", "errors": "Lỗi game báo ra", "built_in": "bản kèm trong app", "assets": "asset", "data": "data", "report": "Báo cáo đầy đủ",
        "stability": "Độ ổn định", "stable": "Không crash, ANR, treo máy hay lỗi", "crashes": "Crash", "anrs": "ANR", "hangs": "Treo máy", "game_errors": "Lỗi game báo", "known": "đã biết", "played": "Mở game {launches} lần, chơi {time}", "usual": "thường", "before": "bản trước",
        "performance": "Hiệu năng", "average": "trung bình", "lowest": "Thấp nhất", "p95": "Khung hình chậm (p95)", "hitches": "Số lần khựng >0,1 s", "worst": "Khựng lâu nhất",
        "resources": "Tài nguyên", "memory": "RAM cao nhất", "unity": "RAM Unity", "load": "Vào Home lần đầu", "reload": "Vào Home lần sau", "size": "APK",
        "tests": "Bài test", "devices": "Máy test", "emulator": "Giả lập", "emulator_note": "Đo trên giả lập: để so giữa các bản, không phải FPS trên điện thoại thật.", "build": "Bản build",
        "crash_cause": "Crash", "tiers": "Phân khúc máy", "tier_note": "{names} là giả lập: chỉ để so giữa các bản, không thay được máy thật.", "play": "Chơi thường", "play_hitches": "Khựng >0,1 s", "device": "Máy", "load_s": "Vào Home, giây", "memory_mb": "RAM, MB", "heat_c": "Pin, °C",
    },
}

# What the bot says (Core's DebugModule/QA), as a sentence. {0}, {1}: the groups. A group in ELEMENTS is an element of the screen.
SENTENCES = [
    (r"Could not tap (.+?): it is covered by (.+?)\.?$", {"en": "The bot could not tap {0}: {1} is in front of it.", "vi": "Bot không bấm được {0} vì bị {1} che mất."}),
    (r"Could not tap (.+?): it is not on the screen\.?$", {"en": "The bot could not find {0} on the screen.", "vi": "Bot không thấy {0} trên màn hình."}),
    (r"Could not tap (.+?): it is disabled\.?$", {"en": "{0} is there, but it is switched off.", "vi": "Có {0} trên màn hình nhưng đang bị khoá, không bấm được."}),
    (r"Could not tap (.+?): it does not stop moving\.?$", {"en": "{0} never stands still, so it cannot be tapped.", "vi": "{0} cứ chuyển động mãi nên không bấm được."}),
    (r"Could not tap (.+?): the tap did not get to it\.?$", {"en": "The bot tapped {0} and nothing happened.", "vi": "Bot đã bấm {0} nhưng game không phản hồi."}),
    (r"Waited (\d+) s for (.+?)\.?$", {"en": "After {0} s there was still no sign of: {1}.", "vi": "Chờ {0} giây vẫn không thấy: {1}."}),
    (r"The Home was not ready after (\d+) s \(in front: (.+)\)\.?$", {"en": "The Home did not come back within {0} s; {1} was on the screen.", "vi": "Sau {0} giây game vẫn chưa về Home, màn hình đang là {1}."}),
    (r"The game did not get back to its Home: (.+)$", {"en": "The game could not go back to the Home after the test before: {0}", "vi": "Game không về được Home sau bài trước: {0}"}),
    (r"The game did not get back to its Home\.?$", {"en": "The game could not go back to the Home after the test before.", "vi": "Game không về được Home sau bài trước."}),
    (r"Expected: (.+)$", {"en": "This should be so, and is not: {0}", "vi": "Điều này phải đúng nhưng không đúng: {0}"}),
    (r"(.+): expected (.*), got (.*)$", {"en": "{0} should be {1}, but is {2}.", "vi": "{0} phải là {1}, nhưng game ra {2}."}),
    (r"Not finished after (\d+) s\.?$", {"en": "Still not finished after {0} s.", "vi": "Quá {0} giây vẫn chưa xong."}),
    (r"(\d+) error\(s\) logged, the first: (.+)$", {"en": "The game logged {0} error(s). The first: {1}", "vi": "Game báo {0} lỗi. Lỗi đầu tiên: {1}"}),
    (r"Launch \d+: the game died\.?$", {"en": "The game crashed.", "vi": "Game bị crash, tự tắt giữa chừng."}),
    (r"ANR: .*$", {"en": "The game stopped answering (ANR).", "vi": "Game đơ, Android báo không phản hồi (ANR)."}),
    (r"Launch \d+: no sign of life for (\d+) s\.?$", {"en": "The game hung: nothing happened for {0} s.", "vi": "Game bị treo, đứng im {0} giây."}),
    (r"FPS under the (\d+) wanted with ([\d/]+) enemies: ([\d/]+)\.?$", {"en": "{2} FPS with {1} enemies, wanted {0}", "vi": "{2} FPS khi có {1} quái, mục tiêu {0}"}),
    (r"The game ended in the step '(.*)'$", {"en": "The game closed by itself while doing: {0}", "vi": "Game tự tắt khi đang làm: {0}"}),
]
SENTENCES = [(re.compile(pattern), texts) for pattern, texts in SENTENCES]
CHAPTER = re.compile(r"^(?:chapter|Chapter) (\d+): (.+)$")
ELEMENT = re.compile(r'^\w+(?:#([\w-]+))?(?: "(.*)")?$')


def words(language):
    return WORDS.get(language, WORDS["en"])


def thing(text):
    """An element as the bot describes it (Label#label-title "HELLO"), as a person would name it: its text, else its name."""
    match = ELEMENT.match(text)
    if match and (match[2] or match[1]):
        return f"**“{match[2]}”**" if match[2] else f"`{match[1]}`"
    return f"**{text}**"


def explain(message, language="en"):
    """One line of the bot as a sentence."""
    line = (message or "").strip().split("\n")[0].strip()
    chapter = CHAPTER.match(line)
    if chapter:
        return f"Chapter {chapter[1]}: {explain(chapter[2], language)}"
    for pattern, texts in SENTENCES:
        match = pattern.match(line)
        if match:
            groups = [thing(group) if pattern.pattern.startswith("Could not tap") else group for group in match.groups()]
            return texts.get(language, texts["en"]).format(*groups)
    return line


def reasons(message, language="en", most=4):
    """The sentences of a failure: its first line; for a test of many chapters one for each chapter."""
    lines = [line for line in (message or "").splitlines() if line.strip()]
    lines = lines[:1] + [line for line in lines[1:] if CHAPTER.match(line)]
    return [explain(line, language) for line in lines[:most]] + (["…"] if len(lines) > most else [])
