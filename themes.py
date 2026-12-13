"""Shared colors and home illustration for GTK and Tk."""
from i18n import tr
from dataclasses import dataclass

from storage import DATA, atomic_write


@dataclass(frozen=True)
class Theme:
    name: str
    page: str
    panel: str
    ink: str
    muted: str
    line: str
    tint: str
    accent: str
    hover: str
    sun: str
    dark: bool = False


THEMES = {
    "bay": Theme(tr("맑은 바다"), "#f4f7fc", "#ffffff", "#203453", "#596d87", "#dce4ef",
                 "#e4efff", "#275fc0", "#1c4ea5", "#ffb353"),
    "leaf": Theme(tr("새잎"), "#f1f7f3", "#fcfffc", "#213c32", "#547164", "#d5e7dc",
                  "#d9f2e4", "#197352", "#115a42", "#f6bb55"),
    "sand": Theme(tr("모래빛"), "#faf5ee", "#fffdf9", "#4c3427", "#7e6251", "#ebdece",
                  "#fae5d4", "#ab4c26", "#89391b", "#f5b047"),
    "dusk": Theme(tr("저녁 항구"), "#191e2b", "#242c3c", "#edf2ff", "#b2bed6", "#3a455b",
                  "#344665", "#99bfff", "#b5d0ff", "#ffd397", True),
}
FILE = DATA / "theme"


def current():
    try:
        return THEMES.get(FILE.read_text(encoding="ascii").strip(), THEMES["bay"])
    except (OSError, UnicodeError):
        return THEMES["bay"]


def save(key):
    theme = THEMES[key]
    atomic_write(FILE, key.encode("ascii"))
    return theme


def harbor_scene(t):
    """Shape, fill, coordinates in a 320 x 156 drawing."""
    return [
        ("oval", t.tint, (86, 6, 234, 154)),
        ("oval", t.sun, (192, 32, 224, 64)),
        ("poly", t.line, (45, 109, 91, 82, 109, 88, 150, 70, 199, 91, 227, 79, 280, 109)),
        ("poly", t.panel, (50, 110, 92, 94, 116, 98, 168, 85, 209, 98, 232, 89, 278, 110)),
        ("poly", t.accent, (147, 46, 147, 28, 169, 33, 149, 39, 149, 46)),
        ("poly", t.ink, (146, 34, 149, 34, 149, 102, 146, 102)),
        ("poly", t.accent, (154, 42, 192, 94, 154, 94)),
        ("poly", t.hover, (141, 53, 141, 94, 111, 94)),
        ("poly", t.ink, (103, 99, 201, 99, 189, 111, 114, 111)),
        ("line", t.accent, (22, 112, 298, 112)),
        ("line", t.accent, (76, 120, 124, 120)),
        ("line", t.accent, (145, 120, 189, 120)),
        ("line", t.sun, (201, 120, 233, 120)),
        ("line", t.accent, (129, 129, 165, 129)),
        ("line", t.accent, (180, 129, 195, 129)),
        ("line", t.muted, (73, 54, 79, 57, 85, 54)),
        ("line", t.muted, (95, 37, 102, 41, 109, 37)),
    ]


def home_text(host, hosts):
    if host:
        return host["name"], f'{host["user"]}@{host["address"]}  ·  {host["port"]}'
    if hosts:
        return tr("어디에 접속할까요?"), tr("호스트를 더블클릭하면 SSH로 연결됩니다.")
    return tr("첫 호스트를 추가하세요"), tr("새 연결을 등록하거나 접속 정보를 가져오세요.")


def host_tab_title(name):
    """Keep the entire tab caption, including the ellipsis, within 12 characters."""
    return name if len(name) <= 12 else name[:11] + "…"
