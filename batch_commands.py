"""Prepare commands explicitly submitted to the open terminal tabs."""
from i18n import tr
from snippets import snippet_input


def shell_prompt_note():
    return tr("대상 탭을 모두 빈 셸 프롬프트에 둔 상태에서 실행하세요.")


def terminal_input(command):
    if any((ord(char) < 32 and char not in "\t\n\r") or 127 <= ord(char) <= 159 for char in command):
        raise ValueError(tr("명령에 사용할 수 없는 제어 문자가 있습니다."))
    return snippet_input(command.replace("\r\n", "\n").replace("\r", "\n")) + "\r"
