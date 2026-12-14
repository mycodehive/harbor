"""Application language and refreshable UI strings."""
from messages import MESSAGES
from storage import DATA, atomic_write

LANGUAGES = {"ko": "한국어", "en": "English", "ja": "日本語"}
FILE = DATA / "language"


def preference():
    try:
        code = FILE.read_text(encoding="ascii").strip()
    except (OSError, UnicodeError):
        return "ko"
    return code if code in LANGUAGES else "ko"


def save(code):
    global LANGUAGE
    if code not in LANGUAGES:
        raise ValueError(code)
    atomic_write(FILE, code.encode("ascii"))
    LANGUAGE = code


LANGUAGE = preference()


class Message(str):
    """Retain source and arguments only for app text, never user data."""
    def __new__(cls, source, args):
        text = source
        if LANGUAGE != "ko" and source in MESSAGES:
            text = MESSAGES[source][0 if LANGUAGE == "en" else 1]
        result = super().__new__(cls, text.format(*args) if args else text)
        result.source, result.args = source, args
        return result


def tr(source, *args):
    return Message(source, args)


def current(value):
    if isinstance(value, Message):
        return Message(value.source, tuple(current(arg) for arg in value.args))
    return value


def title():
    return "Language" if LANGUAGE == "en" else tr("언어") + " / Language"


def privacy_text():
    from pathlib import Path
    suffix = "" if LANGUAGE == "en" else "." + LANGUAGE
    return Path(__file__).with_name("PRIVACY" + suffix + ".md").read_text(encoding="utf-8")


def manual_url():
    path = "README.md" if LANGUAGE == "en" else f"manual/README.{LANGUAGE}.md"
    return "https://github.com/mycodehive/harbor/blob/main/" + path
