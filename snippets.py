"""Prepare editable command lines for both desktop terminals."""
import shlex


def snippet_input(command):
    # A multiline snippet must reach the shell as a single editable input line.
    # Literal newlines can submit commands and a tab can trigger shell completion.
    if any(char in command for char in "\r\n\t"):
        escaped = command.replace("\\", "\\\\").replace("\r", "\\r").replace("\n", "\\n").replace("\t", "\\t")
        return 'eval "$(printf %b ' + shlex.quote(escaped) + ')"'
    return command
