"""Host-scoped command history from echoed shell lines, never raw keyboard input."""
import hashlib
import json
import re
import time
import weakref
from i18n import tr

PROMPT = re.compile(r"^(?:[^\r\n]{0,180}?[#$%❯➜›>]) ([^\s].*)$")
SECRET = re.compile(
    r"password|passwd|passphrase|credential|secret|token|authorization|bearer|cookie|"
    r"api[-_]?key|private[-_]?key|access[-_]?key|sshpass|--user\b|(?:^|\s)-[puP]\S*|"
    r"://[^/\s]*@|\b(?:gh[pousr]_|github_pat_|AKIA|sk-)[\w-]+|[A-Za-z0-9_+/=-]{32,}|"
    r"\b(?:export|setenv|read|login)\b|(?:^|\s)\w+=\S|비밀번호|パスワード", re.I)
DAYS = (-1, 0, 1, 7, 30, 90)


def allowed(command):
    return (0 < len(command) <= 2048 and command.isprintable()
            and not command[0].isspace() and not SECRET.search(command))


def prompt_command(line):
    match = PROMPT.fullmatch(line.rstrip())
    if match and not SECRET.search(line[:match.start(1)]):
        return match[1]
    return ""


def choices():
    return [tr("기록 끄기"), tr("메모리만")] + [tr("암호화 · {0}일", d) for d in DAYS[2:]]


def captions():
    return [tr("즐겨찾기"), tr("복사"), tr("터미널 입력"), tr("스니펫 등록"), tr("삭제"), tr("전체 삭제")]


def host_key(host):
    fields = [host.get(k) for k in ("id", "user", "address", "port")]
    return hashlib.sha256(json.dumps(fields).encode()).hexdigest()


def prune(data):
    now = time.time()
    for key, bucket in list(data.items()):
        days = bucket["days"]
        if days > 0:
            bucket["rows"] = [r for r in bucket["rows"] if r[1] >= now-days*86400]
        if not bucket["rows"] and not days:
            del data[key]


class History:
    def __init__(self, vault, host):
        self.vault = vault
        self.key = host_key(host)
        self.window = None
        self.pending = []
        self.error = ""
        self.refresh = None
        if not hasattr(vault, "history_views"):
            vault.history_views = weakref.WeakSet()
        vault.history_views.add(self)

    @property
    def days(self):
        return self.vault.history.get(self.key, {}).get("days", 0)

    def rows(self, query="", favorites=False):
        prune(self.vault.history)
        q = query.strip().casefold()
        return [(cmd, time.strftime("%Y-%m-%d %H:%M", time.localtime(ts)), star)
                for cmd, ts, star in self.vault.history.get(self.key, {}).get("rows", [])
                if (star or not favorites) and q in cmd.casefold() and allowed(cmd)]

    def change(self, action, command="", days=None):
        store = self.vault.history
        prune(store)
        before = store.get(self.key)
        old = self.days
        days = days if action == "settings" else old
        if days > 0 and not any(host_key(h) == self.key for h in self.vault.data["hosts"]):
            raise ValueError(tr("저장된 호스트만 암호화 보관을 사용할 수 있습니다."))
        if days not in DAYS or (days > 0 and not self.vault.cipher):
            raise ValueError(tr("암호화 보관은 앱 비밀번호 설정 후 사용할 수 있습니다."))
        rows = list(before["rows"]) if before else []
        if action == "add":
            if days < 0 or not allowed(command):
                return
            star = any(r[2] for r in rows if r[0] == command)
            rows = [[command, int(time.time()), star]] + [r for r in rows if r[0] != command]
        elif action == "star":
            rows = [[c,t,not f if c == command else f] for c,t,f in rows]
        elif action == "delete":
            rows = [r for r in rows if r[0] != command]
        elif action == "clear" or days < 0:
            rows = []
        store[self.key] = {"days": days, "rows": rows[:500]}
        prune(store)
        if old != days or days > 0:
            try:
                self.vault.save()
            except OSError:
                if before is None:
                    store.pop(self.key, None)
                else:
                    store[self.key] = before
                raise
        self.error = ""
        for view in list(self.vault.history_views):
            if view.key == self.key and view.window and view.refresh:
                view.refresh()

    def record(self, command):
        try:
            self.change("add", command.rstrip())
        except (OSError, ValueError) as exc:
            self.error = tr("저장 실패 · {0}", exc)

            if self.window and self.refresh:
                self.refresh()

    def watch(self, row):
        if self.days >= 0:
            self.pending = [(r,t) for r,t in self.pending if time.monotonic()-t < 8][-7:]
            self.pending.append((row, time.monotonic()))

    def finish(self, line):
        _, started = self.pending.pop(0)
        if time.monotonic()-started < 8:
            self.record(prompt_command(line))

