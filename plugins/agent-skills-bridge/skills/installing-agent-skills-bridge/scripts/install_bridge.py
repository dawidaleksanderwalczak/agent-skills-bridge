#!/usr/bin/env python3
"""Install or update the agent-skills-bridge kit in a project. Standard library only.

The kit makes Claude Code load the Agent Skills that a project keeps in .agents/skills. This script
copies the kit's files from ../assets/kit to the project's .claude folder, adds the kit's hooks to
.claude/settings.json next to the hooks that are already there, sets what git or svn needs, and
then checks its own work. It never commits, never prompts and never writes through a link.

Its answer is one JSON object on stdout, the report, whose "outcome" says the same as the exit
code. It writes nothing to stderr: Windows PowerShell 5.1 turns a program's stderr into errors of
its own once it is redirected, and would then report a failure where there was none.
"""
import json
import os
import re
import subprocess
import sys

NEEDS = (3, 11)  # the oldest Python that the installer runs on

EXIT_OK = 0  # installed or already current, and verified
EXIT_BLOCKED = 1  # something is in the way: nothing in the project was changed
EXIT_USAGE = 2  # wrong arguments
EXIT_INCOMPLETE = 3  # the project was changed, but a later step failed
EXIT_PYTHON = 4  # started with a Python older than 3.11, and no newer one is on PATH

EXIT_CODES = (
    "Exit codes, each with the report's 'outcome': "
    "0 = installed or current: done and verified; or would change: what a dry run found. "
    "1 = blocked: nothing in the project was changed; the report's 'blockers' say why. "
    "2 = wrong arguments: the report's 'message' says which. "
    "3 = incomplete: the project was changed, but a later step failed; the report's 'problems' say which. "
    "4 = python too old: started with a Python older than 3.11, and no newer one is on PATH."
)

# -- a Python that is too old -------------------------------------------------------------------
#
# From here to the version check, the code also runs on a Python that is too old for the rest, so
# it keeps to what Python 3.6 knows, and the whole file keeps to syntax that such a Python reads.
# On many machines `python3` is older than 3.11 while a newer Python is there under another name,
# python3.12 for example. The installer looks for that one and goes on with it, so that whoever
# started it need not know the name.
#
# The annotations of the signatures in this part are strings: an old Python evaluates them when it
# defines the function, and list[str] is an error before Python 3.9, as str | None is before 3.10.

STARTED_BY = "ASB_INSTALLER_STARTED_BY"  # tells the newer Python which version started the installer
VERSIONED = re.compile(r"python3\.(\d{1,3})")
PROBE = "import os, sys; print('%d.%d.%d %s %s' % (tuple(sys.version_info[:4]) + (os.name,)))"
# A first start can take this long where security software checks every new program.
PROBE_TIMEOUT = 30


def named_project(arguments: "list[str]") -> "str | None":
    """The folder that --project names on a command line, or None. The last one counts, as it does
    for the parser."""
    named = None
    for index, argument in enumerate(arguments):
        if argument == "--project" and index + 1 < len(arguments):
            named = arguments[index + 1]
        elif argument.startswith("--project="):
            named = argument[len("--project=") :]
    return named


def same_folder(one: "str | os.PathLike[str]", other: "str | os.PathLike[str]") -> bool:
    """True when two paths name the same folder. The file system is asked, because a folder has
    more than one spelling: through a link, in another letter case, as a short name on Windows."""
    try:
        return os.path.samefile(one, other)
    except (OSError, ValueError):
        return os.path.normcase(os.path.abspath(one)) == os.path.normcase(os.path.abspath(other))


def pythons_on_path(avoid: "tuple[str | None, ...]" = ()) -> "list[list[str]]":
    """The commands on PATH that may start another Python, best first: python3.<n> from the highest
    n down, then python3, then python, then the py launcher on Windows. Each is a list to start a
    process with. Only PATH entries that are absolute folders are searched, and never a folder in
    `avoid`: the working directory and the project are input."""
    windows = os.name == "nt"
    avoided = [folder for folder in avoid if folder]
    seen = set([os.path.normcase(os.path.abspath(sys.executable or os.curdir))])  # the Python that runs this
    found: list[tuple[tuple[int, int], int, list[str]]] = []
    for folder in os.environ.get("PATH", "").split(os.pathsep):
        folder = folder.strip('"')
        if not os.path.isabs(folder) or any(same_folder(folder, input_folder) for input_folder in avoided):
            continue
        try:
            entries = sorted(os.listdir(folder))
        except OSError:
            continue  # PATH names folders that do not exist on most machines
        for entry in entries:
            name = entry.lower() if windows else entry
            if windows:
                if not name.endswith(".exe"):
                    continue  # a .bat or .cmd wrapper would put the arguments through cmd.exe
                name = name[:-4]
            versioned = VERSIONED.fullmatch(name)
            if versioned:
                if (3, int(versioned.group(1))) < NEEDS:
                    continue
                order = (0, -int(versioned.group(1)))
            elif name in ("python3", "python"):
                order = (1 if name == "python3" else 2, 0)
            elif windows and name == "py":
                order = (3, 0)
            else:
                continue
            path = os.path.join(folder, entry)
            key = os.path.normcase(os.path.abspath(path))
            if key in seen or os.path.isdir(path) or not (windows or os.access(path, os.X_OK)):
                continue
            seen.add(key)  # PATH often names a folder twice
            found.append((order, len(found), [path, "-3"] if order[0] == 3 else [path]))
    return [command for _, _, command in sorted(found)]


def version_of(command: "list[str]") -> "tuple[tuple[int, ...], str, str] | None":
    """What a command answers when asked for its Python version and the system it is built for, as
    ((3, 12, 4), "final", "nt"). None when it does not start, does not answer in time or is no
    Python 3: PATH holds placeholders that only offer to install Python, and wrappers whose
    Python is gone."""
    try:
        process = subprocess.Popen(command + ["-I", "-S", "-c", PROBE], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    except (OSError, ValueError):
        return None
    try:
        answer = process.communicate(timeout=PROBE_TIMEOUT)[0]
    except subprocess.TimeoutExpired:
        try:
            process.kill()
        except OSError:
            pass
        return None
    match = re.fullmatch(r"(\d+)\.(\d+)\.(\d+) (\w+) (\w+)", answer.decode("ascii", "replace").strip())
    if process.returncode != 0 or not match:
        return None
    return tuple(int(number) for number in match.group(1, 2, 3)), match.group(4), match.group(5)


def go_on_with_a_newer_python() -> int:
    """Start the installer again with a Python on PATH that is new enough, and return its exit
    code. Where there is none, say so in a report and return EXIT_PYTHON."""
    arguments = sys.argv[1:]
    looked_at: list[str] = []
    chosen = None
    commands = []
    if not os.environ.get(STARTED_BY):  # a Python that was handed the installer hands it to no third one
        try:
            commands = pythons_on_path((os.getcwd(), named_project(arguments)))
        except Exception:  # whatever happens here, the answer is the report below
            pass
    for command in commands:
        found = version_of(command)
        if found is None:
            looked_at.append("%s: did not start" % " ".join(command))
            continue
        version, level, system = found
        if system != os.name:
            # On Windows, a Python of MSYS2 or Cygwin reads a path such as C:\Users differently.
            looked_at.append("%s: Python %d.%d.%d, built for another system (%s)" % ((" ".join(command),) + version + (system,)))
            continue
        looked_at.append("%s: Python %d.%d.%d" % ((" ".join(command),) + version))
        if version[:2] < NEEDS:
            continue
        if level == "final":
            chosen = command
            break
        chosen = chosen or command  # a pre-release only if no final release turns up
    if chosen is not None:
        environment = dict(os.environ)
        environment[STARTED_BY] = "%d.%d.%d" % tuple(sys.version_info[:3])
        try:
            return subprocess.call(chosen + ["-I", "-S", os.path.abspath(__file__)] + arguments, env=environment)
        except OSError as error:
            looked_at.append("%s: %s" % (" ".join(chosen), error.strerror or error))
    report = {
        "outcome": "python too old",
        "message": "The installer needs Python %d.%d or newer. It was started with Python %d.%d.%d (%s) and found no newer "
        "one on PATH." % (NEEDS + tuple(sys.version_info[:3]) + (sys.executable or "path unknown",)),
        "looked_at": looked_at,
        "fix": "Install Python %d.%d or newer, or put the one that is installed on PATH, then run the installer again. "
        "Without Python, the kit can be installed by hand: see docs/manual-installation.md in the "
        "agent-skills-bridge repository." % NEEDS,
    }
    if sys.stdout is not None:  # None where the caller closed it
        sys.stdout.write(json.dumps(report, indent=2) + "\n")  # in ASCII: this Python may print in any encoding
    return EXIT_PYTHON


if sys.version_info < NEEDS:
    sys.exit(go_on_with_a_newer_python())

# -- from here on, Python 3.11 or newer -----------------------------------------------------------

import argparse
import copy
import errno
import hashlib
import shutil
import stat
import tempfile
from pathlib import Path
from typing import Any, NoReturn, cast

# A value of a JSON text. Unlike Any, it lets isinstance() tell the type checker what a dict or a
# list holds.
JSON = dict[str, Any] | list[Any] | str | int | float | bool | None

WINDOWS = os.name == "nt"
# The endings of the programs that Windows starts by itself. PATHEXT names more, such as .VBS.
STARTABLE = (".com", ".exe", ".bat", ".cmd")

KIT = Path(__file__).resolve().parent.parent / "assets" / "kit"

# The kit's own files: (file under assets/kit, file in the project). The installer creates them and
# replaces them when their text differs from the kit's.
OWNED = (
    ("hooks/agent-skills-bridge.sh", ".claude/hooks/agent-skills-bridge.sh"),
    ("hooks/agent-skills-bridge.ps1", ".claude/hooks/agent-skills-bridge.ps1"),
    ("hooks/agent-skills-bridge.md", ".claude/hooks/agent-skills-bridge.md"),
)
# Files that the project may already have. The installer never replaces one of them.
SETTINGS = ("settings.json", ".claude/settings.json")
GITATTRIBUTES = ("hooks/.gitattributes", ".claude/hooks/.gitattributes")
ANCHOR = ("skills/.gitignore", ".claude/skills/.gitignore")
SCRIPT = ".claude/hooks/agent-skills-bridge.sh"
SCRIPT_PS1 = ".claude/hooks/agent-skills-bridge.ps1"
SKILLS = ".claude/skills"
FOLDERS = (".claude", ".claude/hooks", SKILLS)

DRAFT = ".installing"  # the ending of a file while it is written: see Changes.draft()
EOL_RULE = b"*.sh text eol=lf"  # the line that keeps the shell script LF in every git checkout
BRIDGE_MARK = "agent-skills-bridge."  # every hook command of the kit names one of its scripts
IGNORE_FLAG = "--fix-gitignore"
# The spellings of a rule that ignores the whole .claude folder, which the installer can rewrite.
WHOLE_FOLDER_RULES = (".claude", ".claude/", "/.claude", "/.claude/")

# git and svn answer a local question within a second. A minute covers a network drive and the
# security software that makes every process start slow on some Windows machines.
TOOL_TIMEOUT = 60
# The bridge's status command starts a few dozen processes. Claude Code gives the session hook the
# same 120 seconds (see "timeout" in the kit's settings.json).
STATUS_TIMEOUT = 120
# How long ending a program that did not answer may take, each step of it.
STOP_TIMEOUT = 15


def inside(folder: str | Path, parent: str | Path) -> bool:
    """True when a folder is the other one or lies in it. The file system is asked at every step
    upwards, because a folder has more than one spelling: through a link, in another letter case,
    with a prefix such as \\\\?\\, or by the name of a share."""
    try:
        folder = os.path.realpath(folder)
    except (OSError, ValueError):  # no path at all: a name with a NUL in it
        return False
    while not same_folder(folder, parent):
        above = os.path.dirname(folder)
        if above == folder:
            return False
        folder = above
    return True


def lf(data: bytes) -> bytes:
    """The bytes with LF line ends. The kit's files are compared and written that way."""
    return data.replace(b"\r\n", b"\n")


def is_link(path: str | Path) -> bool:
    """True for a symbolic link and for a Windows junction. A OneDrive placeholder is neither."""
    try:
        info = os.lstat(path)
    except OSError:
        return False
    if stat.S_ISLNK(info.st_mode):
        return True
    links = (getattr(stat, "IO_REPARSE_TAG_SYMLINK", 0xA000000C), getattr(stat, "IO_REPARSE_TAG_MOUNT_POINT", 0xA0000003))
    return getattr(info, "st_reparse_tag", 0) in links


def locate(name: str, project: str | Path | None = None) -> str | None:
    """Absolute path of a program on PATH. Only PATH entries that are absolute folders are
    searched, and never the working directory or the project's top folder: the project is input.
    shutil.which() does not do for this. On Windows before Python 3.12 it looks into the working
    directory first, and a file of that name in the project hides the program that PATH has."""
    avoided = [folder for folder in (os.getcwd(), project) if folder is not None]
    endings = [""]
    if WINDOWS:
        named = [ending for ending in os.environ.get("PATHEXT", "").split(os.pathsep) if ending.lower() in STARTABLE]
        endings = named or list(STARTABLE)
    for folder in os.environ.get("PATH", "").split(os.pathsep):
        folder = folder.strip('"')
        if not os.path.isabs(folder) or any(same_folder(folder, input_folder) for input_folder in avoided):
            continue
        for ending in endings:
            found = os.path.join(folder, name + ending)
            if os.path.isfile(found) and (WINDOWS or os.access(found, os.X_OK)):
                return os.path.abspath(found)
    return None


class Job:
    """Windows: a job object for a program and everything it starts. Ending the job ends all of it.

    `taskkill /T` does less: it goes from each process to the ones that name it as their parent,
    and finds nothing behind a process that has ended. In Git Bash that is the rule: a script's
    `sleep` or `sed` is started by a copy of the shell that ends at once.

    The program must be in the job before it starts anything, so it is started suspended, put into
    the job, and only then let run. Git's bin\\bash.exe shows why: it is a small launcher, and it
    has started the real shell before a job could be made for it."""

    SUSPENDED = 0x00000004  # CREATE_SUSPENDED, which subprocess has no name for
    kernel32: Any  # ctypes.WinDLL or None; the type has no name here, where ctypes is not imported
    handle: int | None

    def __init__(self, process: subprocess.Popen[bytes]) -> None:
        self.kernel32 = self.handle = None
        self.let_run = False  # whether the suspended program runs now
        try:
            import ctypes
            from ctypes import wintypes

            kernel32 = getattr(ctypes, "WinDLL")("kernel32", use_last_error=True)
            kernel32.CreateJobObjectW.restype = wintypes.HANDLE
            kernel32.CreateJobObjectW.argtypes = (wintypes.LPVOID, wintypes.LPCWSTR)
            kernel32.OpenProcess.restype = wintypes.HANDLE
            kernel32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
            kernel32.AssignProcessToJobObject.restype = wintypes.BOOL
            kernel32.AssignProcessToJobObject.argtypes = (wintypes.HANDLE, wintypes.HANDLE)
            kernel32.TerminateJobObject.restype = wintypes.BOOL
            kernel32.TerminateJobObject.argtypes = (wintypes.HANDLE, wintypes.UINT)
            kernel32.CloseHandle.restype = wintypes.BOOL
            kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
            ntdll = getattr(ctypes, "WinDLL")("ntdll")
            ntdll.NtResumeProcess.restype = ctypes.c_long
            ntdll.NtResumeProcess.argtypes = (wintypes.HANDLE,)
            # The rights that the assignment asks for (PROCESS_SET_QUOTA, PROCESS_TERMINATE) and the
            # right to let the program run (PROCESS_SUSPEND_RESUME).
            opened = kernel32.OpenProcess(0x0100 | 0x0001 | 0x0800, False, process.pid)
            if not opened:
                return
            try:
                job = kernel32.CreateJobObjectW(None, None)
                if job and kernel32.AssignProcessToJobObject(job, opened):
                    self.kernel32, self.handle = kernel32, job
                elif job:
                    kernel32.CloseHandle(job)  # a Windows that refuses the job: stop() uses taskkill
                self.let_run = ntdll.NtResumeProcess(opened) == 0
            finally:
                kernel32.CloseHandle(opened)
        except Exception:  # no ctypes: run() starts the program again, the plain way
            pass

    def end(self) -> bool:
        """End every program in the job. False when there is no job or Windows refuses."""
        return self.handle is not None and bool(self.kernel32.TerminateJobObject(self.handle, 1))

    def close(self) -> None:
        """Let go of the job. Programs in it go on running."""
        if self.handle is not None:
            self.kernel32.CloseHandle(self.handle)
            self.handle = None


def run(argv: list[str], cwd: str, timeout: int = TOOL_TIMEOUT, env: dict[str, str] | None = None, feed: bytes | None = None) -> tuple[int | None, str, str]:
    """Run a program that cannot prompt: its input is `feed`, or nothing. Returns (exit code or
    None, stdout, stderr). A program that does not answer in time is ended, and the wait is over
    soon after `timeout`, whatever the programs do that it has started."""

    def start(flags: int = 0) -> subprocess.Popen[bytes]:
        return subprocess.Popen(
            argv,
            cwd=cwd,
            env=env,
            stdin=subprocess.DEVNULL if feed is None else subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            creationflags=flags,
        )

    job = None
    try:
        if WINDOWS:
            process = start(Job.SUSPENDED)
            job = Job(process)
            if not job.let_run:  # it would stay suspended: end it, and start it without a job
                job.close()
                job = None
                process.kill()
                process.wait()
                for pipe in (process.stdin, process.stdout, process.stderr):
                    if pipe is not None:
                        pipe.close()
                process = start()
        else:
            process = start()
    except (OSError, ValueError) as error:
        return None, "", getattr(error, "strerror", None) or str(error)
    try:
        out, err = process.communicate(feed, timeout=timeout)
    except subprocess.TimeoutExpired:
        stop(process, job)
        return None, "", "no answer within %d seconds" % timeout
    except BaseException:  # Ctrl-C
        stop(process, job)
        raise
    finally:
        if job is not None:
            job.close()
    return process.returncode, out.decode("utf-8", "replace"), err.decode("utf-8", "replace")


def stop(process: subprocess.Popen[bytes], job: Job | None = None) -> None:
    """End a program that did not answer, and wait for nothing beyond STOP_TIMEOUT.

    subprocess.run() does not do for this on Windows: it ends the program and then waits until the
    last program that holds the pipes has ended. A git or an svn that hangs behind a shell would
    hold the installer for as long as it hangs. So on Windows everything that the program started
    is ended with it, through its job, and where there is no job, as far as taskkill finds it.

    Elsewhere only the program itself is ended, as subprocess.run() does it. What it started stays
    in the installer's own process group: a session that is ended by its group takes all of it
    along, which a group or a session of the program's own would prevent."""
    if WINDOWS and not (job is not None and job.end()):
        taskkill = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32", "taskkill.exe")
        try:
            subprocess.run(
                [taskkill, "/F", "/T", "/PID", str(process.pid)],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=STOP_TIMEOUT,
            )
        except (OSError, subprocess.TimeoutExpired):
            pass
    try:
        process.kill()
    except OSError:
        pass
    try:
        process.wait(timeout=STOP_TIMEOUT)
    except (subprocess.TimeoutExpired, OSError):
        pass
    if not WINDOWS:  # on Windows a thread of subprocess may still read from them, and close() would wait for it
        for pipe in (process.stdin, process.stdout, process.stderr):
            try:
                if pipe is not None:
                    pipe.close()
            except OSError:
                pass


class Blocked(Exception):
    """Raised when writing failed and everything was put back."""


class Changes:
    """The file writes of one installation. Either all of them stay, or none does."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.backups: Path | None = None  # a folder outside the project, made when the first file is replaced
        self.written: list[tuple[str, bool]] = []  # (path, had a file before)
        self.folders: list[Path] = []  # folders this run created
        self.left: list[str] = []  # what undo() could not put back

    def backups_shown(self) -> str | None:
        """The backup folder under the name that other programs find it by, or None when this run
        replaced no file. A Python from the Microsoft Store keeps what it writes below AppData,
        the temp folder included, in a place of its own, and only the real path leads there."""
        return None if self.backups is None else os.path.realpath(self.backups)

    def draft(self, target: Path, mode: int = 0o600) -> str:
        """A new, empty file next to the target. It is written and then moved over the target, so
        that no reader ever sees half a file. Its name is made up and the file is created in one
        step that fails where the name is taken: whatever the project holds next to the target, a
        link under a likely name included, is neither followed nor replaced. The system makes of
        the mode what it makes of it for any new file."""
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOINHERIT", 0) | getattr(os, "O_NOFOLLOW", 0)
        for _ in range(100):
            name = "%s.%s%s" % (target, os.urandom(4).hex(), DRAFT)
            try:
                os.close(os.open(name, flags, mode))
            except FileExistsError:
                continue
            except PermissionError:
                # Windows says this where a folder has the name, and also where the target's
                # folder takes no new file. tempfile.mkstemp() does not tell the two apart: in an
                # older Python it tries one name after another without end (checked with 3.11.9).
                if os.path.isdir(name):
                    continue
                raise
            return name
        raise FileExistsError(errno.EEXIST, "No name is free for a draft of the file", str(target))

    def drop(self, draft: str) -> None:
        """Take away a draft that was not moved. It is this run's own file, read-only or not."""
        if os.path.lexists(draft):
            try:
                os.chmod(draft, stat.S_IREAD | stat.S_IWRITE)
                os.unlink(draft)
            except OSError:
                pass

    def write(self, rel: str, data: bytes) -> None:
        target = self.root / rel
        for folder in reversed([p for p in target.parents if self.root in p.parents]):
            if not folder.exists():
                folder.mkdir()
                self.folders.append(folder)
        existed = target.exists()
        if existed:
            if self.backups is None:
                self.backups = Path(tempfile.mkdtemp(prefix="agent-skills-bridge-backup-"))
            copy_to = self.backups / rel
            copy_to.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(target, copy_to)
        # The draft of a file that is there is its owner's alone until it has that file's mode.
        # The draft of a new file is made as any new file is.
        draft = self.draft(target) if existed else self.draft(target, 0o666)
        try:
            with open(draft, "wb") as file:
                file.write(data)
            if existed:
                shutil.copymode(target, draft)
            self.written.append((rel, existed))
            os.replace(draft, target)
        finally:
            self.drop(draft)

    def undo(self) -> list[str]:
        """Put every file back. Returns what could not be put back."""
        failed: list[str] = []
        for rel, existed in reversed(self.written):
            target = self.root / rel
            try:
                if not existed:
                    if target.exists():
                        target.unlink()
                    continue
                kept = cast(Path, self.backups) / rel
                if target.is_file() and target.read_bytes() == kept.read_bytes():
                    continue  # the write never got there
                # The way back is the way in: a draft, moved over the target. A copy into the
                # target would fail where the file is read-only, which the move never asked about.
                draft = self.draft(target)
                try:
                    shutil.copy2(kept, draft)
                    os.replace(draft, target)
                finally:
                    self.drop(draft)
            except OSError as error:
                failed.append("%s: %s" % (rel, error.strerror or error))
        for folder in reversed(self.folders):
            try:
                folder.rmdir()
            except OSError:
                pass  # something else is in it by now: it stays
        self.written = []
        self.folders = []
        self.left += failed
        return failed


class Installer:
    def __init__(self, args: argparse.Namespace) -> None:
        self.args = args
        self.root: Path = None  # set by find_project()  # pyright: ignore[reportAttributeAccessIssue]
        self.kit: dict[str, bytes] = {}
        self.kit_hooks: dict[str, list[JSON]] = {}
        self.git: str | None = None  # path of git when the project is a git work tree that git answers for
        self.top: Path | None = None  # the top folder of that work tree; git names its ignore files from there
        self.svn: str | None = None  # path of svn when the project is an svn working copy
        self.is_git = False
        self.is_svn = False
        self.plan: list[dict[str, Any]] = []  # {"path", "action", "why", "data"}
        self.changes: Changes | None = None
        self.report: dict[str, Any] = {
            "outcome": None,
            "project": None,
            "vcs": [],
            "kit_version": None,
            "dry_run": bool(args.dry_run),
            "files": [],
            "vcs_steps": [],
            "blockers": [],
            "problems": [],
            "notes": [],
            "status_shell": None,
            "status": None,
            "backups": None,
            "next_steps": [],
        }

    # -- reporting ---------------------------------------------------------------------------

    def block(self, ident: str, message: str, fix: str, **more: str) -> None:
        self.report["blockers"].append({"id": ident, "message": message, "fix": fix, **more})

    def note(self, text: str) -> None:
        self.report["notes"].append(text)

    def problem(self, text: str) -> None:
        self.report["problems"].append(text)

    def step(self, rel: str, action: str, why: str, data: bytes | None = None) -> None:
        self.plan.append({"path": rel, "action": action, "why": why, "data": data})

    def changing(self) -> list[dict[str, Any]]:
        return [entry for entry in self.plan if entry["data"] is not None]

    def finish(self, outcome: str, code: int) -> int:
        self.report["outcome"] = outcome
        self.report["files"] = [{key: entry[key] for key in ("path", "action", "why")} for entry in self.plan]
        if self.changes is not None and self.changes.backups is not None:
            self.report["backups"] = self.changes.backups_shown()
        for key in ("vcs_steps", "status_shell", "status", "backups"):  # said only where there is something to say
            if not self.report[key]:
                del self.report[key]
        return code

    # -- the kit -----------------------------------------------------------------------------

    def load_kit(self) -> None:
        missing: list[str] = []
        for asset, _ in (*OWNED, SETTINGS, GITATTRIBUTES, ANCHOR):
            try:
                self.kit[asset] = lf((KIT / asset).read_bytes())
            except OSError:
                missing.append(asset)
        if not missing:
            try:
                self.kit_hooks = json.loads(self.kit[SETTINGS[0]].decode("utf-8"))["hooks"]
                sound = isinstance(self.kit_hooks, dict) and all(isinstance(groups, list) for groups in self.kit_hooks.values())  # the type says what the file should hold, and this finds out whether it does  # pyright: ignore[reportUnnecessaryIsInstance]
            except (ValueError, KeyError, TypeError):
                sound = False
            if not sound or not self.kit[OWNED[0][0]].startswith(b"#!/bin/sh") or EOL_RULE not in self.kit[GITATTRIBUTES[0]]:
                missing.append("a file with the text it should have")
        if missing:
            self.block(
                "kit-incomplete",
                "The kit next to this installer is not complete: %s is missing in %s." % (", ".join(missing), KIT),
                "Copy the whole skill folder again from the agent-skills-bridge repository, then run the installer again.",
            )
            return
        digest = hashlib.sha256()
        for asset in sorted(self.kit):
            digest.update(asset.encode("utf-8") + b"\0" + self.kit[asset] + b"\0")
        self.report["kit_version"] = digest.hexdigest()[:12]

    # -- the project and its version control ---------------------------------------------------

    def keep_out_of_path(self, folder: Path) -> None:
        """Take every folder that lies in the project out of this run's PATH, and with it the
        working directory and every entry that is no absolute folder: whatever this run starts,
        it starts in the project, so such an entry counts from there. git, svn and the shell are
        found by PATH, and so is everything that they and the bridge's script start. None of that
        may be a program that the project holds, also where PATH names a folder below the
        project's top: the tools of a build, or a folder that the repository brought."""
        entries = [entry.strip('"') for entry in os.environ.get("PATH", "").split(os.pathsep)]
        kept = [entry for entry in entries if os.path.isabs(entry) and not same_folder(entry, os.getcwd()) and not inside(entry, folder)]
        os.environ["PATH"] = os.pathsep.join(kept)

    def find_project(self) -> None:
        given = self.args.project
        start = Path(os.path.abspath(given)) if given else Path.cwd()
        self.keep_out_of_path(start)
        path = os.environ["PATH"]
        if not given:
            # git names the project then, and git is found by PATH. Every folder from here upwards
            # that holds .git may be the one that it names, so git is looked for outside them all.
            # Where that finds none, git itself lies in one of them, and only the nearest counts.
            around = [folder for folder in (start, *start.parents) if os.path.lexists(folder / ".git")]
            for folder in around:
                self.keep_out_of_path(folder)
            if around and not locate("git", start):
                os.environ["PATH"] = path
                self.keep_out_of_path(around[0])
        git = locate("git", start)
        top = named = None
        if git:
            code, out, _ = run([git, "-C", str(start), "rev-parse", "--show-toplevel"], cwd=str(start))
            if code == 0 and out.strip():
                # The answer counts where the folder that was asked about lies in it. A git that
                # is built for another system spells a folder its own way, which leads nowhere.
                named = os.path.abspath(os.path.join(str(start), out.strip()))
                if inside(start, named):
                    top = Path(named)
        if top is not None:
            os.environ["PATH"] = path  # the folders around the one that git named are no part of the project
        # Without --project, the project is the top folder of the git repository around the
        # working directory. A folder that was named is taken as it is.
        self.root = start if given or top is None else top
        self.keep_out_of_path(self.root)
        self.report["project"] = str(self.root)
        if named and top is None and not given:
            self.block(
                "top-folder-unknown",
                "git names %.300s as the top folder of the repository around the working directory, and that is no "
                "folder that the working directory lies in. A git that is built for another system spells a folder "
                "its own way." % named,
                "Run the installer again with --project and the project's top folder.",
            )
        if given and top is not None and not same_folder(top, self.root):
            self.note(
                "%s is a folder inside the git repository %s. The kit works for Claude Code sessions that start in "
                "the folder it is installed in. If sessions start in the top folder, install it there." % (self.root, top)
            )

    def detect_vcs(self) -> None:
        root = str(self.root)
        git = locate("git", self.root)
        has_git_folder = any((folder / ".git").exists() for folder in (self.root, *self.root.parents))
        if git:
            code, out, err = run(
                [git, "-C", root, "rev-parse", "--is-inside-work-tree", "--show-toplevel", "--absolute-git-dir", "--git-common-dir"],
                cwd=root,
            )
            lines = [line.strip() for line in out.split("\n")]
            if code == 0 and len(lines) > 3 and lines[0] == "true":
                self.git, self.is_git = git, True
                self.top = Path(os.path.abspath(lines[1]))
                common = Path(lines[3])
                if not common.is_absolute():
                    common = self.root / common
                try:
                    linked = not os.path.samefile(lines[2], common)
                except (OSError, ValueError):
                    linked = False
                if linked:
                    self.note(
                        "This folder is a linked git worktree. Claude desktop runs a worktree session with the hooks of "
                        "the main checkout, so the bridge works there once the main checkout has the kit: commit the "
                        "kit on this branch and merge it."
                    )
            elif has_git_folder:
                self.is_git = True
                self.note(
                    "git did not answer for this folder (%s), so the installer could not check whether git ignores the "
                    "kit or keeps the shell script LF. Check both with the bridge's status command." % (err.strip() or "no output")
                )
        elif has_git_folder:
            self.is_git = True
            self.note(
                "This folder is in a git repository, but no git is on PATH, so the installer could not check whether "
                "git ignores the kit or keeps the shell script LF."
            )
        if any((folder / ".svn").is_dir() for folder in (self.root, *self.root.parents)):
            self.is_svn = True
            self.svn = locate("svn", self.root)
        self.report["vcs"] = [name for name, there in (("git", self.is_git), ("svn", self.is_svn)) if there]

    def ask_git(self, *arguments: str, feed: bytes | None = None) -> tuple[int | None, str, str]:
        # core.fsmonitor names a program that git would start: the project is input, so it stays off.
        return run([cast(str, self.git), "-c", "core.fsmonitor=false", "-C", str(self.root), *arguments], cwd=str(self.root), feed=feed)

    def git_files_wanted(self) -> bool:
        """The two files that only git needs. An svn working copy without git gets neither."""
        return self.is_git or not self.is_svn

    # -- checks before anything is written -----------------------------------------------------

    def check_folders(self) -> None:
        for rel in FOLDERS:
            folder = self.root / rel
            if is_link(folder):
                if rel == SKILLS:
                    self.block(
                        "skills-folder-is-link",
                        ".claude/skills is a link (to %s). The bridge leaves a link alone, so it would copy nothing."
                        % os.path.realpath(folder),
                        "This needs the user's consent. To let the bridge take over, delete the link .claude/skills (the "
                        "link only, not the folder it leads to), then run the installer again.",
                        path=rel,
                    )
                else:
                    self.block(
                        "folder-is-link",
                        "%s is a link (to %s). The installer never writes through a link." % (rel, os.path.realpath(folder)),
                        "Install the kit in a project whose %s is a plain folder, or replace the link with a folder." % rel,
                        path=rel,
                    )
            elif folder.exists() and not folder.is_dir():
                self.block("not-a-folder", "%s is a file, and the kit needs a folder of that name." % rel, "Move the file away.", path=rel)
        if self.report["blockers"]:
            return
        wanted = [target for _, target in (*OWNED, SETTINGS)]
        if self.git_files_wanted():
            wanted += [GITATTRIBUTES[1], ANCHOR[1]]
        for rel in wanted:
            target = self.root / rel
            if is_link(target):
                self.block("file-is-link", "%s is a link. The installer never writes through a link." % rel, "Replace the link with a file, or delete it.", path=rel)
            elif target.exists() and not target.is_file():
                self.block("not-a-file", "%s is a folder, and the kit needs a file of that name." % rel, "Move the folder away.", path=rel)

    # -- the plan ------------------------------------------------------------------------------

    def read(self, rel: str) -> bytes | None:
        """The file's bytes, or None when the project has no such file."""
        try:
            return (self.root / rel).read_bytes()
        except FileNotFoundError:
            return None

    def plan_owned(self) -> None:
        for asset, rel in OWNED:
            now = self.read(rel)
            if now is None:
                self.step(rel, "create", "new", self.kit[asset])
            elif lf(now) != self.kit[asset]:
                self.step(rel, "replace", "differs from the kit's file", self.kit[asset])
            elif rel == SCRIPT and b"\r" in now:
                self.step(rel, "replace", "had CRLF line ends, which sh on Linux and macOS cannot read", self.kit[asset])
            else:
                self.step(rel, "keep", "same as the kit's file")
        if self.read(".claude/hooks/agent-skills-bridge.test.sh") is not None:
            self.note(
                ".claude/hooks/agent-skills-bridge.test.sh is from an older kit, which carried its tests into every "
                "project. The kit no longer does, and the installer left the file alone: delete it if nobody uses it."
            )

    def plan_settings(self) -> None:
        asset, rel = SETTINGS
        raw = self.read(rel)
        if raw is None:
            self.step(rel, "create", "new", self.kit[asset])
            return
        manual = "Repair the file, or add the kit's four hook entries to it by hand from %s. Then run the installer again." % (KIT / asset)
        bom = raw.startswith(b"\xef\xbb\xbf")
        try:
            text = raw[3:].decode("utf-8") if bom else raw.decode("utf-8")
        except UnicodeDecodeError:
            self.block("settings-unreadable", ".claude/settings.json is not UTF-8 text, so the installer does not edit it.", manual, path=rel)
            return
        doubles: list[str] = []

        def pairs(items: list[tuple[str, Any]]) -> dict[str, Any]:
            keys = [key for key, _ in items]
            doubles.extend(key for key in set(keys) if keys.count(key) > 1)
            return dict(items)

        def no_number(name: str) -> NoReturn:
            # Python reads NaN and Infinity where JSON has no such words, and Claude Code reads none.
            raise ValueError("%s is no JSON" % name)

        try:
            settings: JSON = json.loads(text, object_pairs_hook=pairs, parse_constant=no_number) if text.strip() else {}
        except (ValueError, RecursionError) as error:
            self.block(
                "settings-unreadable",
                ".claude/settings.json is not valid JSON (%s), so the installer does not edit it." % error,
                manual,
                path=rel,
            )
            return
        if doubles:
            self.block(
                "settings-unreadable",
                ".claude/settings.json names a key twice (%s). Rewriting it would drop one of the two, so the installer "
                "does not edit it." % ", ".join(sorted(set(doubles))),
                manual,
                path=rel,
            )
            return
        hooks: JSON = settings.get("hooks", {}) if isinstance(settings, dict) else None
        if not isinstance(hooks, dict) or not all(isinstance(hooks.get(event, []), list) for event in self.kit_hooks):
            self.block(
                "settings-unreadable",
                ".claude/settings.json does not have the shape of Claude Code settings: 'hooks' must be an object, and "
                "each event in it a list.",
                manual,
                path=rel,
            )
            return
        merged = merge_hooks(cast(dict[str, Any], settings), self.kit_hooks)
        if cast(dict[str, Any], settings).get("disableAllHooks") is True:
            self.note(".claude/settings.json sets disableAllHooks, so Claude Code runs no hook of this project, the bridge's included.")
        if merged == settings:
            self.step(rel, "keep", "already holds the kit's four hook entries")
            return
        # The file keeps its own indentation, line ends, byte order mark and last line end.
        indent = "  "
        for line in text.splitlines()[1:]:
            stripped = line.lstrip(" \t")
            if stripped and stripped != line:
                indent = line[: len(line) - len(stripped)]
                break
        newline = "\r\n" if "\r\n" in text else "\n"
        end = newline if text.endswith("\n") or not text.strip() else ""

        def dump(value: JSON) -> str:
            body = json.dumps(value, indent=indent, ensure_ascii=text.isascii(), allow_nan=False)
            return ("\ufeff" if bom else "") + body.replace("\n", newline) + end

        try:
            as_it_is, with_hooks = dump(settings), dump(merged).encode("utf-8")
        except (ValueError, RecursionError) as error:
            # A number such as 1E400 is JSON, and Python reads it as infinity, which no JSON writer
            # writes: the file would come back as one that Claude Code cannot read. Half of a
            # letter, written as \ud800, is read too, and no UTF-8 file holds it.
            self.block(
                "settings-unreadable",
                ".claude/settings.json holds a value that cannot be written back as it is (%s), so the installer does "
                "not edit it." % error,
                manual,
                path=rel,
            )
            return
        why = "added the kit's hook entries next to the settings that were there"
        if text.strip() and as_it_is != ("\ufeff" if bom else "") + text:
            why += "; the file's layout changed too, because it was not laid out the way a JSON writer does it"
        self.step(rel, "merge", why, with_hooks)

    def plan_git_files(self) -> None:
        for asset, rel in (GITATTRIBUTES, ANCHOR):
            if not self.git_files_wanted():
                self.step(rel, "skip", "only git needs it, and this is an svn working copy")
                continue
            now = self.read(rel)
            if now is None:
                self.step(rel, "create", "new", self.kit[asset])
            elif rel == ANCHOR[1]:
                self.step(rel, "keep", "the project has its own; the bridge needs no line in it")
            elif any(line.split() and line.split()[0] == b"*.sh" and b"eol=lf" in line.split() for line in now.splitlines()):
                self.step(rel, "keep", "already keeps *.sh LF")
            else:
                newline = b"\r\n" if b"\r\n" in now else b"\n"
                gap = b"" if not now or now.endswith(b"\n") else newline
                self.step(rel, "append", "added the line '%s'" % EOL_RULE.decode(), now + gap + EOL_RULE + newline)

    def ignored(self) -> list[tuple[str, ...]]:
        """What git ignores of the kit's files: a list of (source file, line number, rule, path)."""
        paths = [entry["path"] for entry in self.plan if entry["action"] != "skip"]
        code, out, err = self.ask_git("check-ignore", "-v", "-z", "--stdin", feed="".join(path + "\0" for path in paths).encode("utf-8"))
        if code not in (0, 1):
            self.note("git could not say whether it ignores the kit (%s). Check with the bridge's status command." % (err.strip() or "no answer"))
            return []
        fields = out.split("\0")
        matches = [tuple(fields[i : i + 4]) for i in range(0, len(fields) - 3, 4)]
        # git names the rule that decides. One that starts with "!" lets the path through.
        return [match for match in matches if not match[2].startswith("!")]

    def check_ignored(self) -> None:
        if not self.git:
            return
        found = self.ignored()
        if not found:
            return
        rules = sorted({(source, int(line), rule) for source, line, rule, _ in found})
        where = "; ".join("'%s' in %s, line %d" % (rule, source, line) for source, line, rule in rules)
        hidden = ", ".join(sorted({path for *_, path in found}))
        message = "git ignores files of the kit (%s), so they could not be committed. The rule: %s." % (hidden, where)
        edit = self.gitignore_edit(rules)
        if edit is None:
            self.block(
                "kit-ignored-by-git",
                message,
                "Change the rule by hand so that git sees .claude/settings.json, .claude/hooks/ and .claude/skills/. "
                "'A root .gitignore that ignores .claude/' in %s shows how. Then run the installer again." % (KIT / OWNED[2][0]),
            )
        elif not self.args.fix_gitignore:
            self.block(
                "kit-ignored-by-git",
                message,
                "This needs the user's consent. The installer can rewrite that rule in the project's .gitignore, so "
                "that git ignores everything in .claude except settings.json, hooks/ and skills/. The user's own files "
                "in those places then show up in git too. On a yes, run the installer again with %s." % IGNORE_FLAG,
                rerun_with=IGNORE_FLAG,
            )
        else:
            self.step(".gitignore", "edit", "rewrote the rule that ignored the whole .claude folder (%s)" % where, edit)

    def gitignore_edit(self, rules: list[tuple[str, int, str]]) -> bytes | None:
        """The project's .gitignore with its whole-folder rules rewritten, or None when the rules
        are not that simple: a rule in another file, or a wider pattern."""
        target = self.root / ".gitignore"
        if is_link(target) or not target.is_file():
            return None
        lines = target.read_bytes().splitlines(keepends=True)
        for source, number, rule in rules:
            try:
                same = not os.path.isabs(source) and os.path.samefile(cast(Path, self.top) / source, target)
            except (OSError, ValueError):
                same = False
            if not same or rule not in WHOLE_FOLDER_RULES or number > len(lines) or lines[number - 1].strip() != rule.encode():
                return None
        for _, number, rule in rules:
            line = lines[number - 1]
            newline = b"\r\n" if line.endswith(b"\r\n") else b"\n"
            # A rule without a leading slash holds for every .claude folder in the tree. The new
            # rule keeps that, and lets git into the top one only.
            every = b"/.claude/*" if rule.startswith("/") else b"**/.claude/*"
            lines[number - 1] = newline.join((every, b"!/.claude/settings.json", b"!/.claude/hooks/", b"!/.claude/skills/")) + newline
        return b"".join(lines)

    # -- writing and checking --------------------------------------------------------------------

    def apply(self) -> None:
        self.changes = Changes(self.root)
        try:
            for entry in self.changing():
                self.changes.write(entry["path"], entry["data"])
        except OSError as error:
            self.give_up("write-failed", "Could not write %s: %s." % (entry["path"], error.strerror or error), "Free the file or the folder (is it open in a program, or read-only?), then run the installer again.")  # only a write raises OSError, and then there is an entry  # pyright: ignore[reportPossiblyUnboundVariable]
        wrong = self.check_written()
        if wrong:
            self.give_up("check-failed", "The files were written, but a check of them failed: %s" % " ".join(wrong), "Repair what the message names, then run the installer again.")

    def give_up(self, ident: str, message: str, fix: str) -> NoReturn:
        left = cast(Changes, self.changes).undo()
        if left:
            kept = cast(Changes, self.changes).backups_shown()  # None where every file was new
            self.problem(message)
            self.problem("These files could not be put back as they were: %s.%s" % ("; ".join(left), " Their earlier versions are in %s." % kept if kept else ""))
            raise Blocked(False)
        self.block(ident, message + " Everything was put back as it was.", fix)
        raise Blocked(True)

    def check_written(self) -> list[str]:
        wrong: list[str] = []
        for entry in self.changing():
            if self.read(entry["path"]) != entry["data"]:
                wrong.append("%s does not hold what was written." % entry["path"])
        try:
            settings = json.loads((self.read(SETTINGS[1]) or b"").decode("utf-8-sig"))
            hooks = settings["hooks"]
            if not all(group in hooks[event] for event, groups in self.kit_hooks.items() for group in groups):
                wrong.append(".claude/settings.json does not hold the kit's four hook entries.")
        except (ValueError, KeyError, TypeError):
            wrong.append(".claude/settings.json cannot be read back.")
        if self.git:
            if self.git_files_wanted():
                code, out, _ = self.ask_git("check-attr", "-z", "eol", "--", SCRIPT)
                fields = out.split("\0")
                if code == 0 and len(fields) > 2 and fields[2] != "lf":
                    wrong.append(
                        "git does not keep %s LF (eol is '%s'), although .claude/hooks/.gitattributes says so: another "
                        "rule, such as one in .git/info/attributes, overrides it." % (SCRIPT, fields[2])
                    )
            if any(entry["path"] == ".gitignore" for entry in self.changing()):
                still = self.ignored()
                if still:
                    wrong.append(
                        "git still ignores %s after the rule was rewritten: '%s' in %s, line %s."
                        % (", ".join(sorted({path for *_, path in still})), still[0][2], still[0][0], still[0][1])
                    )
        return wrong

    # -- svn ---------------------------------------------------------------------------------------

    def svn_steps(self) -> None:
        """Schedule the kit for svn and set the two properties it needs. Nothing is committed."""
        steps = self.report["vcs_steps"]
        files = [target for _, target in (SETTINGS, *OWNED)]
        if not self.svn:
            missing = (
                "This is an svn working copy, but no svn is on PATH. Run the commands under 'Adopt it in an svn working "
                "copy' in .claude/hooks/agent-skills-bridge.md yourself."
            )
            if self.args.dry_run:
                self.note(missing)
            else:
                self.problem(missing)
            return

        def svn(*arguments: str) -> tuple[int | None, str, str]:
            code, out, err = run([cast(str, self.svn), "--non-interactive", *arguments], cwd=str(self.root))
            return code, out, err.strip()

        def versioned(rel: str) -> bool:
            return svn("info", rel)[0] == 0

        def do(*arguments: str) -> bool:
            line = "svn " + " ".join(arguments)
            if self.args.dry_run:
                steps.append(line)
                return True
            code, _, err = svn(*arguments)
            if code != 0:
                self.problem("'%s' failed: %s" % (line, err or "no message"))
                return False
            steps.append(line)
            return True

        new = [rel for rel in files if not versioned(rel)]
        if new and not do("add", "--parents", *new):
            return
        if not versioned(SKILLS):
            if not self.args.dry_run:
                (self.root / SKILLS).mkdir(parents=True, exist_ok=True)
            # --depth=empty: copies that the bridge made earlier must never be added.
            if not do("add", "--parents", "--depth=empty", SKILLS):
                return
        code, out, _ = svn("propget", "svn:ignore", SKILLS)
        rules = [line.strip() for line in out.splitlines() if line.strip()] if code == 0 else []
        if "*" not in rules:
            # Through a file: svn.exe on Windows turns a * on its command line into file names.
            with tempfile.TemporaryDirectory(prefix="agent-skills-bridge-") as folder:
                value = Path(folder) / "svn-ignore.txt"
                value.write_text("\n".join((*rules, "*")) + "\n", encoding="utf-8", newline="\n")
                if self.args.dry_run:
                    steps.append("svn propset svn:ignore <%s> %s" % (", ".join((*rules, "*")), SKILLS))
                elif do("propset", "svn:ignore", "-F", str(value), SKILLS):
                    steps[-1] = "svn propset svn:ignore <%s> %s" % (", ".join((*rules, "*")), SKILLS)
                else:
                    return
        if svn("propget", "svn:eol-style", SCRIPT)[1].strip() != "LF":
            do("propset", "svn:eol-style", "LF", SCRIPT)

    # -- the bridge's own check ----------------------------------------------------------------------

    def hook_shell(self) -> tuple[str, str | None]:
        """The shell that Claude Code runs this project's hooks in, as (kind, program): Git Bash
        on Windows where there is one, PowerShell otherwise, /bin/sh everywhere else."""
        if os.name != "nt":
            return ("sh", "/bin/sh") if os.path.exists("/bin/sh") else ("sh", locate("sh", self.root))
        candidates: list[Path] = []
        if os.environ.get("CLAUDE_CODE_GIT_BASH_PATH"):
            candidates.append(Path(os.environ["CLAUDE_CODE_GIT_BASH_PATH"]))
        for variable in ("ProgramFiles", "ProgramFiles(x86)"):
            if os.environ.get(variable):
                candidates.append(Path(os.environ[variable]) / "Git" / "bin" / "bash.exe")
        git = locate("git", self.root)
        if git:  # <Git>/cmd/git.exe, or <Git>/mingw64/bin/git.exe
            candidates += [folder / "bin" / "bash.exe" for folder in Path(git).parents[1:3]]
        for candidate in candidates:
            if candidate.is_file():
                return "sh", str(candidate)
        system = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe"
        if system.is_file():
            return "powershell", str(system)
        return "powershell", locate("powershell", self.root) or locate("pwsh", self.root)

    def environment(self) -> dict[str, str]:
        """The environment for the bridge's script: without ASB_CMD, which would make the run a
        hook's, and with a PATH that names absolute folders only, and none that is the working
        directory or lies in the project. The script finds git, svn and every tool it starts by
        PATH, and the project is input."""
        environment = {key: value for key, value in os.environ.items() if key != "ASB_CMD"}
        folders = [folder.strip('"') for folder in os.environ.get("PATH", "").split(os.pathsep)]
        kept = [folder for folder in folders if os.path.isabs(folder) and not same_folder(folder, os.getcwd()) and not inside(folder, self.root)]
        if not kept:
            # An empty PATH is no PATH to a shell: sh looks into the working directory then, which
            # is the project. The system's own folders stand in for it.
            kept = [os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32")] if WINDOWS else ["/usr/bin", "/bin"]
        environment["PATH"] = os.pathsep.join(kept)
        return environment

    def run_status(self) -> None:
        kind, program = self.hook_shell()
        if not program:
            self.problem("No shell was found to run the bridge's status command in, so the installed script was not started once.")
            return
        if kind == "sh":
            argv = [program, (self.root / SCRIPT).as_posix(), "status"]
        else:
            argv = [program, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(self.root / SCRIPT_PS1), "status"]
        code, out, err = run(argv, cwd=str(self.root), timeout=STATUS_TIMEOUT, env=self.environment())
        lines = [line.rstrip() for line in out.splitlines() if line.strip()]
        self.report["status_shell"] = program
        self.report["status"] = lines
        if code != 0:
            self.problem("The bridge's status command did not run in %s: %s" % (program, err.strip() or "exit code %s" % code))
        elif not any(line.split()[:1] == ["hooks"] and "runs the bridge" in line for line in lines):
            self.problem("The bridge's status command does not report its hooks in .claude/settings.json.")
        # What the bridge itself finds wrong in the project is for the user to know. Copies that
        # are out of date are not among it: the first session makes them.
        for line in lines:
            if line.split()[:1] in (["conflicts"], ["note"], ["left"], ["switch"]) or "not ignored" in line or "is not in svn" in line:
                self.note("The bridge's status command says: " + " ".join(line.split()))

    def next_steps(self) -> None:
        steps = self.report["next_steps"]
        added = any(entry["path"] == SCRIPT and entry["action"] == "create" for entry in self.plan)
        message = "%s agent-skills-bridge (kit %s)" % ("Add" if added else "Update", self.report["kit_version"])
        if self.git:
            paths = [entry["path"] for entry in self.plan if entry["action"] != "skip"]
            code, out, _ = self.ask_git("status", "--porcelain", "--untracked-files=all", "--", *paths)
            if code == 0 and out.strip():
                steps.append(
                    "The kit is not committed yet. Teammates get the bridge with their next pull once it is: "
                    "`git add -- %s`, then `git commit -m \"%s\"`. The installer commits nothing." % (" ".join(paths), message)
                )
        if self.is_svn and self.report["vcs_steps"]:
            steps.append(
                "The kit and its svn properties are scheduled, not committed. Review them with `svn status`, then commit, "
                "for example with the message \"%s\". The installer commits nothing." % message
            )
        skills = self.root / ".agents" / "skills"
        if not (skills.is_dir() and any((entry / "SKILL.md").is_file() for entry in skills.iterdir())):
            steps.append("The project has no skill in .agents/skills yet. Put each skill in .agents/skills/<name>/SKILL.md; the bridge copies it to .claude/skills.")
        steps.append(
            "Start a new Claude Code session in this project, and trust the folder if Claude Code asks: hooks are read "
            "when a session starts, and that session copies the skills to .claude/skills. Until then the bridge's "
            "status calls the copies out of date, which is as it should be. The kit needs Claude Code 2.1.220 or newer."
        )
        steps.append("Optional: 'Manual test' in .claude/hooks/agent-skills-bridge.md shows the whole chain working in about ten minutes.")

    # -- the whole run -------------------------------------------------------------------------------

    def install(self) -> int:
        self.load_kit()
        if self.report["blockers"]:
            return self.finish("blocked", EXIT_BLOCKED)
        self.find_project()
        if self.report["blockers"]:
            return self.finish("blocked", EXIT_BLOCKED)
        self.detect_vcs()
        self.check_folders()
        if not self.report["blockers"]:
            self.plan_owned()
            self.plan_settings()
            self.plan_git_files()
            self.check_ignored()
        if self.report["blockers"]:
            return self.finish("blocked", EXIT_BLOCKED)
        changed = bool(self.changing())
        if self.args.dry_run:
            if self.is_svn:
                self.svn_steps()
            return self.finish("would change" if changed or self.report["vcs_steps"] else "current", EXIT_OK)
        try:
            self.apply()
        except Blocked as blocked:
            put_back = blocked.args[0]
            return self.finish("blocked" if put_back else "incomplete", EXIT_BLOCKED if put_back else EXIT_INCOMPLETE)
        if self.is_svn:
            self.svn_steps()
        self.run_status()
        self.next_steps()
        if self.report["problems"]:
            return self.finish("incomplete", EXIT_INCOMPLETE)
        return self.finish("installed" if changed or self.report["vcs_steps"] else "current", EXIT_OK)


def merge_hooks(settings: dict[str, Any], kit_hooks: dict[str, list[JSON]]) -> dict[str, Any]:
    """The settings with the kit's hook entries in them. The project's own hooks stay where they
    are. Hook entries of an older kit are replaced, wherever they sit under the kit's events."""
    merged = copy.deepcopy(settings)
    hooks = merged.setdefault("hooks", {})

    def of_bridge(hook: JSON) -> bool:
        return isinstance(hook, dict) and isinstance(hook.get("command"), str) and BRIDGE_MARK in hook["command"]

    def count(groups: list[JSON]) -> int:
        return sum(1 for group in groups if isinstance(group, dict) for hook in group.get("hooks") or [] if of_bridge(hook))  # kept as it is: "hooks" is taken for a list  # pyright: ignore[reportUnknownVariableType, reportUnknownArgumentType]

    for event, wanted in kit_hooks.items():
        current: list[JSON] = hooks.get(event, [])
        if all(group in current for group in wanted) and count(current) == count(wanted):
            continue
        kept: list[JSON] = []
        for group in current:
            if isinstance(group, dict) and isinstance(group.get("hooks"), list) and any(of_bridge(hook) for hook in group["hooks"]):
                rest = [hook for hook in group["hooks"] if not of_bridge(hook)]
                if rest:
                    kept.append({**group, "hooks": rest})
            else:
                kept.append(group)
        hooks[event] = kept + copy.deepcopy(wanted)
    return merged


def render(report: dict[str, JSON]) -> str:
    """The report as JSON with one line for each file, step and message: short enough to read."""
    parts: list[str] = []
    for key, value in report.items():
        if isinstance(value, list) and value and key != "vcs":
            items = ",\n".join("    " + json.dumps(item, ensure_ascii=False) for item in value)
            parts.append("  %s: [\n%s\n  ]" % (json.dumps(key), items))
        else:
            parts.append("  %s: %s" % (json.dumps(key), json.dumps(value, ensure_ascii=False)))
    return "{\n" + ",\n".join(parts) + "\n}"


class Arguments(argparse.ArgumentParser):
    """A parser that reports wrong arguments the way the installer reports everything else: as a
    JSON object on stdout."""

    def error(self, message: str) -> NoReturn:
        print(render({"outcome": "wrong arguments", "message": message, "usage": " ".join(self.format_usage().split()[1:])}))
        sys.exit(EXIT_USAGE)


def main() -> int:
    for stream in (sys.stdout, sys.stderr):  # a pipe on Windows is not UTF-8 before Python 3.15
        if stream is not None:  # a stream that the caller closed
            stream.reconfigure(encoding="utf-8", errors="replace")  # the stubs call the two streams TextIO, which has no reconfigure()  # pyright: ignore[reportAttributeAccessIssue, reportUnknownMemberType]
    parser = Arguments(
        description="Install or update the agent-skills-bridge kit in a project: the hooks that make Claude Code load "
        "the Agent Skills in .agents/skills. Prints a JSON report on stdout and nothing on stderr. Never commits and "
        "never prompts. Started with a Python older than 3.11, it goes on with a newer one from PATH.",
        epilog=EXIT_CODES,
        allow_abbrev=False,
    )
    parser.color = False  # Python 3.14 and newer colour the help, even in a pipe where FORCE_COLOR is set  # pyright: ignore[reportAttributeAccessIssue]
    parser.add_argument("--project", metavar="FOLDER", help="the project's top folder (default: the top folder of the git repository around the working directory, or the working directory itself)")
    parser.add_argument("--dry-run", action="store_true", help="report what would be done, and change nothing")
    parser.add_argument(IGNORE_FLAG, action="store_true", help="when the project's .gitignore ignores the whole .claude folder, rewrite that rule so that git sees the kit; only after the user agreed")
    args = parser.parse_args()
    if args.project is not None and not Path(args.project).is_dir():
        hint = ""
        git_bash = re.fullmatch(r"/([A-Za-z])(/.*)?", args.project) if WINDOWS else None
        if '"' in args.project:
            # Windows PowerShell 5.1 hands over "C:\my project\" with the closing quote, and the
            # arguments after it, as part of the path.
            hint = " The value holds a quotation mark: write the path without a backslash at its end."
        elif git_bash:
            # Git Bash turns /c/Users/... into C:/Users/... before it starts a Windows program.
            # PowerShell and cmd hand the path over as it is.
            hint = " That is Git Bash's spelling of a path: outside Git Bash, write %s:%s." % (git_bash.group(1).upper(), git_bash.group(2) or "/")
        parser.error("--project: %s is not a folder.%s" % (args.project, hint))
    os.environ["NoDefaultCurrentDirectoryInExePath"] = "1"  # Windows: do not look for programs in "."
    started_by = os.environ.pop(STARTED_BY, "")

    installer = Installer(args)
    if re.fullmatch(r"\d+\.\d+\.\d+", started_by):
        installer.note(
            "Python %s started the installer, which needs Python %d.%d or newer. It went on with Python %d.%d.%d (%s)."
            % ((started_by,) + NEEDS + tuple(sys.version_info[:3]) + (sys.executable,))
        )
    try:
        code = installer.install()
    except Exception as error:  # the report must say what state the project is in, whatever happened
        if installer.changes is not None and installer.changes.written:
            installer.changes.undo()
        left = installer.changes.left if installer.changes is not None else []  # also from an undo before the failure
        message = "The installer failed: %s: %s." % (type(error).__name__, error)
        if left or installer.report.get("vcs_steps"):
            installer.problem(message + " The project may be changed in part.")
            code = installer.finish("incomplete", EXIT_INCOMPLETE)
        else:
            installer.block("installer-failed", message + " Nothing in the project was changed.", "Report this to the kit's maintainer.")
            code = installer.finish("blocked", EXIT_BLOCKED)
    print(render(installer.report))
    return code


if __name__ == "__main__":
    sys.exit(main())
