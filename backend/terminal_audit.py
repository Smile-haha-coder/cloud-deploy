"""Interactive terminal input tracking and configurable command restrictions.

This is an application-level safeguard. Shell expansion and programs running
inside the PTY cannot be reliably interpreted by a client-side terminal.
"""
import re
import shlex
from datetime import datetime, timezone

DEFAULT_RULES = ["rm -rf /", "rm -fr /", "mkfs", "shutdown", "reboot", "dd if=", "wipefs", "halt"]


def normalize_policy(value):
    value = value if isinstance(value, dict) else {}
    raw = value.get("rules", DEFAULT_RULES)
    if not isinstance(raw, list) or len(raw) > 100:
        raise ValueError("限制规则必须是最多 100 条的列表")
    rules = []
    for item in raw:
        if not isinstance(item, str) or len(item) > 160 or "\n" in item or "\r" in item:
            raise ValueError("每条规则必须是 160 字以内的单行文本")
        item = item.strip()
        if item and item not in rules:
            rules.append(item)
    return {"enabled": value.get("enabled", True) is not False, "rules": rules}


def redact_command(command):
    sensitive = (
        r"(?i)(password|passwd|token|secret|api[_-]?key|authorization|private[_-]?key)",
        r"(?i)\b(?:pass|pwd|passwd)\s*=",
        r"(?i)\b(?:mysql|mysqldump|mariadb|mariadb-dump)\b[^\n;&|]*\s-p\S+",
        r"(?i)\bsshpass\b[^\n;&|]*\s-p(?:\s|[^-])",
        r"(?i)[a-z][a-z0-9+.-]*://[^/\s@]+:[^/\s@]+@",
    )
    if any(re.search(pattern, command) for pattern in sensitive):
        return "[包含敏感字段，已隐藏]"
    return command[:4096]


def matching_rule(command, rules):
    # Match command positions, including common sudo wrappers and pipelines.
    try:
        lexer = shlex.shlex(command, posix=True, punctuation_chars=";&|")
        lexer.whitespace_split = True
        lexer.commenters = ""
        tokens = list(lexer)
    except ValueError:
        tokens = command.split()
    segments = [[]]
    for token in tokens:
        if token and all(ch in ";&|" for ch in token):
            segments.append([])
        else:
            segments[-1].append(token.casefold())
    for words in segments:
        while words and re.match(r"^[a-z_][a-z0-9_]*=", words[0]):
            words.pop(0)
        if words and words[0] == "sudo":
            words.pop(0)
            while words and words[0].startswith("-"):
                option = words.pop(0)
                if option in ("-u", "-g", "--user", "--group") and words:
                    words.pop(0)
        if words and words[0] in ("command", "exec"):
            words.pop(0)
        for rule in rules:
            try:
                parts = [part.casefold() for part in shlex.split(rule)]
            except ValueError:
                continue
            if not parts or len(words) < len(parts):
                continue
            if words[:len(parts)-1] != parts[:-1]:
                continue
            last = parts[-1]
            actual = words[len(parts)-1]
            if actual == last or (last.endswith(("=", "/")) and actual.startswith(last)) or (
                    len(parts) == 1 and actual.startswith(last + ".")):
                return rule
    return ""


def utc_stamp():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


_SHELL_PROMPT = re.compile(r"(?:^|[\r\n])(?:[^\r\n]{0,200}[@:~/\]][^\r\n]{0,100}|bash-[\d.]+)?[#$%]\s*$")
_ANSI = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")


class TerminalInput:
    """Track simple input and hide unrecognized interactive edits."""
    def __init__(self):
        self.line = ""
        self.uncertain = False
        self.prompt_ready = False
        self.line_is_shell = None

    def observe_output(self, text):
        # Only record text entered at a recognized shell prompt. Other PTY
        # interactions can contain passwords or application input.
        clean = _ANSI.sub("", str(text))
        if not self.line and _SHELL_PROMPT.search(clean):
            self.prompt_ready = True

    def feed(self, text, policy):
        """Yield (bytes-to-send as text, event). Stop after a blocked submit."""
        policy = normalize_policy(policy)
        text = str(text)
        paste_shell = bool(self.prompt_ready or self.line_is_shell)
        for ch in text:
            if self.line_is_shell is None:
                self.line_is_shell = self.prompt_ready
            if ch in "\r\n":
                command = self.line
                matched = matching_rule(command, policy["rules"]) if (self.line_is_shell or paste_shell) else ""
                blocked = policy["enabled"] and bool(matched)
                event = None
                if command or self.uncertain:
                    event = {"command": (redact_command(command) if self.line_is_shell and not self.uncertain else "[交互输入已隐藏]"), "status": "已阻止" if blocked else "已发送",
                             "rule": matched or ("无法识别的编辑操作" if self.uncertain else ""),
                             "timestamp": utc_stamp()}
                # A multiline paste can contain several shell commands in one
                # request. Stop treating later lines as shell commands after
                # entering an interactive program or a password prompt.
                first = command.strip().split(None, 1)[0] if command.strip() else ""
                if first.casefold() in ("mysql", "mariadb", "psql", "redis-cli", "vim", "vi",
                                        "nano", "ssh", "sudo", "su", "python", "python3", "bash"):
                    paste_shell = False
                self.line = ""
                self.uncertain = False
                self.prompt_ready = False
                self.line_is_shell = None
                yield ("\x03" if blocked else ch), event
                if blocked:
                    return
            elif ch == "\x03" or ch == "\x15":
                self.line = ""
                self.uncertain = False
                self.line_is_shell = None
                if ch == "\x03":
                    self.prompt_ready = False
                yield ch, None
            elif ch in ("\x7f", "\x08"):
                self.line = self.line[:-1]
                yield ch, None
            elif ch.isprintable():
                if len(self.line) >= 4096:
                    self.uncertain = True
                else:
                    self.line += ch
                yield ch, None
            else:
                self.uncertain = True
                yield ch, None
