"""Per-user Windows installation and native notification activation."""
from i18n import tr
import ctypes
import json
import os
import re
import secrets
import shutil
import stat
import subprocess
import sys
import tempfile
from contextlib import contextmanager
from pathlib import Path, PureWindowsPath
from xml.etree import ElementTree
from zipfile import ZipFile

from storage import DATA, atomic_write
from updater import fetch_package, latest_update, version_number

APP_ID = "io.local.HarborSSH"
ACTIVATOR = "{12738F08-0726-4ABD-AB70-5230F6F7A04B}"
SCHEME = "harbor-ssh-update"
APP_EXE = "Harbor-SSH.exe"
TOAST_NAME = "harbor-update"
UPDATE_ROOT = DATA / "updates"
ACTIVE_VERSION = UPDATE_ROOT / "active-version"
OFFER = UPDATE_ROOT / "notification.json"
ARCHIVE_ROOT = "Harbor-SSH"
UNPACKED_LIMIT = 350 * 1024 * 1024


def check(current):
    installed = installed_version()
    if installed and version_number(installed) > version_number(current):
        return None
    return latest_update(current, "x64", "windows")


def installed_version():
    try:
        version = ACTIVE_VERSION.read_text(encoding="ascii").strip()
        if re.fullmatch(r"[0-9]{1,9}(?:\.[0-9]{1,9}){2}", version) and installed_exe(version).is_file():
            return version
    except (OSError, UnicodeError):
        pass
    return None


def installed_exe(version):
    return UPDATE_ROOT / "versions" / version / APP_EXE


def set_app_id():
    function = ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID
    function.argtypes = (ctypes.c_wchar_p,)
    function.restype = ctypes.c_long
    function(APP_ID)


def current_executable():
    return Path(sys.executable).resolve()


def register_notifications(executable, start_menu=None):
    import pythoncom
    import winreg
    from win32com.propsys import propsys
    from win32com.shell import shell

    start = start_menu or Path(os.environ["APPDATA"]) / "Microsoft/Windows/Start Menu/Programs"
    start.mkdir(parents=True, exist_ok=True)
    key = pythoncom.MakeIID("{9F4C2855-9F79-4B39-A8D0-E1D42DE1D5F3}")
    pythoncom.CoInitialize()
    try:
        link = pythoncom.CoCreateInstance(shell.CLSID_ShellLink, None, pythoncom.CLSCTX_INPROC_SERVER,
                                          shell.IID_IShellLink)
        link.SetPath(str(executable))
        link.SetWorkingDirectory(str(executable.parent))
        link.SetIconLocation(str(executable), 0)
        properties = link.QueryInterface(propsys.IID_IPropertyStore)
        properties.SetValue((key, 5), propsys.PROPVARIANTType(APP_ID, pythoncom.VT_LPWSTR))
        # 72 is VT_CLSID, which older pywin32 builds do not export.
        properties.SetValue((key, 26), propsys.PROPVARIANTType(pythoncom.MakeIID(ACTIVATOR), 72))
        properties.Commit()
        link.QueryInterface(pythoncom.IID_IPersistFile).Save(str(start / "Harbor SSH.lnk"), 1)
        del properties, link
    finally:
        pythoncom.CoUninitialize()
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, rf"Software\Classes\{SCHEME}") as protocol:
        winreg.SetValueEx(protocol, "", 0, winreg.REG_SZ, "URL:Harbor SSH Update")
        winreg.SetValueEx(protocol, "URL Protocol", 0, winreg.REG_SZ, "")
        with winreg.CreateKey(protocol, r"shell\open\command") as command:
            winreg.SetValueEx(command, "", 0, winreg.REG_SZ, f'"{executable}" --install-update "%1"')


def notification_xml(version, token):
    url = f"{SCHEME}://install/{token}"
    toast = ElementTree.Element("toast", {"activationType": "protocol", "launch": url})
    visual = ElementTree.SubElement(toast, "visual")
    binding = ElementTree.SubElement(visual, "binding", {"template": "ToastGeneric"})
    ElementTree.SubElement(binding, "text").text = tr("Harbor SSH 업데이트")
    ElementTree.SubElement(binding, "text").text = tr("v{0}을 설치할 수 있습니다.", version)
    actions = ElementTree.SubElement(toast, "actions")
    ElementTree.SubElement(actions, "action", {"content": tr("업데이트"), "arguments": url,
                                                "activationType": "protocol"})
    return ElementTree.tostring(toast, encoding="unicode")


def notify(update, executable):
    from winrt.windows.data.xml.dom import XmlDocument
    from winrt.windows.ui.notifications import ToastNotification, ToastNotificationManager

    register_notifications(executable)
    UPDATE_ROOT.mkdir(parents=True, exist_ok=True)
    token = secrets.token_hex(24)
    atomic_write(OFFER, json.dumps({"token": token, "version": update.version}).encode())
    document = XmlDocument()
    document.load_xml(notification_xml(update.version, token))
    toast = ToastNotification(document)
    toast.tag = TOAST_NAME
    ToastNotificationManager.create_toast_notifier(APP_ID).show(toast)


@contextmanager
def install_lock():
    import msvcrt

    UPDATE_ROOT.mkdir(parents=True, exist_ok=True)
    with (UPDATE_ROOT / "install.lock").open("a+b") as lock:
        if not lock.tell():
            lock.write(b"0")
            lock.flush()
        lock.seek(0)
        try:
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError as error:
            raise ValueError(tr("다른 업데이트 설치가 진행 중입니다.")) from error
        try:
            yield
        finally:
            lock.seek(0)
            msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)


def claim_offer(uri):
    match = re.fullmatch(rf"{SCHEME}://install/([0-9a-f]{{48}})/?", uri)
    if not match:
        raise ValueError(tr("유효하지 않은 업데이트 알림입니다."))
    offer = json.loads(OFFER.read_text(encoding="utf-8"))
    if not secrets.compare_digest(offer["token"], match.group(1)):
        raise ValueError(tr("만료된 업데이트 알림입니다."))
    version_number(offer["version"])
    OFFER.unlink()
    return offer["version"]


def unpack_package(archive, target):
    files = 0
    size = 0
    seen = set()
    with ZipFile(archive) as bundle:
        for entry in bundle.infolist():
            path = entry.filename
            parts = path.rstrip("/").split("/")
            if (parts[0] != ARCHIVE_ROOT or any(
                    name in ("", ".", "..") or name.endswith((".", " ")) or
                    re.search(r'[\\:*?"<>|\x00-\x1f]', name) or PureWindowsPath(name).is_reserved()
                    for name in parts) or stat.S_ISLNK(entry.external_attr >> 16)):
                raise ValueError(tr("ZIP에 허용되지 않는 경로가 있습니다."))
            key = "/".join(parts).casefold()
            if key in seen:
                raise ValueError(tr("ZIP에 중복 경로가 있습니다."))
            seen.add(key)
            files += 1
            size += entry.file_size
            if files > 20000 or size > UNPACKED_LIMIT:
                raise ValueError(tr("Windows 업데이트의 압축 해제 한도가 초과되었습니다."))
            destination = target.joinpath(*parts[1:])
            if entry.is_dir():
                destination.mkdir(parents=True, exist_ok=True)
            else:
                destination.parent.mkdir(parents=True, exist_ok=True)
                with bundle.open(entry) as source, destination.open("xb") as output:
                    shutil.copyfileobj(source, output, length=128 * 1024)


def smoke_test(executable, version, receipt):
    result = subprocess.run([str(executable), "--self-test", str(receipt)], stdin=subprocess.DEVNULL,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=45,
                            env=dict(os.environ, PYINSTALLER_RESET_ENVIRONMENT="1"))
    if result.returncode or not receipt.is_file() or receipt.read_text(encoding="utf-8") != version:
        raise ValueError(tr("설치한 Windows 실행 파일을 시작할 수 없습니다."))


def install_locked(update):
    current = installed_version()
    if current and version_number(current) >= version_number(update.version):
        return current
    if update.platform != "windows":
        raise ValueError(tr("Windows용 업데이트 패키지가 아닙니다."))
    destination = installed_exe(update.version).parent
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".install-", dir=destination.parent) as work:
        work = Path(work)
        archive = work / "release.zip"
        package = work / "package"
        package.mkdir()
        fetch_package(update, archive)
        unpack_package(archive, package)
        executable = package / APP_EXE
        version_file = package / "_internal" / "VERSION"
        if not executable.is_file() or not version_file.is_file() or version_file.read_text().strip() != update.version:
            raise ValueError(tr("Windows 패키지의 버전 또는 실행 파일을 확인할 수 없습니다."))
        smoke_test(executable, update.version, work / "started.txt")
        receipt_name = ".harbor-package-sha256"
        (package / receipt_name).write_text(update.sha256, encoding="ascii")
        if destination.exists():
            # A previous run may have stopped after moving the directory.
            receipt = destination / receipt_name
            if not receipt.is_file() or receipt.read_text(encoding="ascii") != update.sha256:
                raise ValueError(tr("같은 버전의 설치 폴더를 검증할 수 없습니다."))
            smoke_test(destination / APP_EXE, update.version, work / "existing.txt")
        else:
            package.rename(destination)
        atomic_write(ACTIVE_VERSION, (update.version + "\n").encode("ascii"))
    return update.version


def install(update):
    with install_lock():
        return install_locked(update)


def install_from_notification(current, uri):
    with install_lock():
        offered = claim_offer(uri)
        installed = installed_version()
        if installed and version_number(installed) >= version_number(offered):
            return installed
        update = latest_update(current, "x64", "windows")
        if update is None or update.version != offered:
            raise ValueError(tr("알림의 버전이 더 이상 최신 릴리스가 아닙니다. 앱에서 다시 확인하세요."))
        return install_locked(update)


def launch_installed(current):
    if not getattr(sys, "frozen", False):
        return False
    active = installed_version()
    if active and version_number(active) > version_number(current):
        executable = installed_exe(active)
        subprocess.Popen([str(executable)], cwd=executable.parent, close_fds=True,
                         env=dict(os.environ, PYINSTALLER_RESET_ENVIRONMENT="1"))
        return True
    return False
