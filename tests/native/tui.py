import fcntl
import os
import pty
import re
import select
import signal
import struct
import termios
import time

ANSI = re.compile(
    r"\x1b\[[0-?]*[ -/]*[@-~]|\x1b[\]PX^_].*?(?:\x07|\x1b\\)|\x1b[()][A-Z0-9]|\x1b.",
    re.DOTALL,
)


def compact(text):
    return "".join(text.lower().split())


def chat(args, cwd, env, ready, prompt, reply):
    pid, fd = pty.fork()
    if not pid:
        try:
            os.chdir(cwd)
            os.execvpe(args[0], args, os.environ | env | {"TERM": "xterm-256color"})
        finally:
            os._exit(1)

    output = bytearray()

    def screen():
        return compact(ANSI.sub("", output.decode(errors="replace")))

    def wait_for(text, stage):
        start = len(screen())
        deadline = time.monotonic() + 30
        target = compact(text)
        while target not in screen()[start:]:
            remaining = deadline - time.monotonic()
            if remaining <= 0 or not select.select([fd], [], [], remaining)[0]:
                raise AssertionError(f"{args[0]} timed out waiting for {stage}")
            data = os.read(fd, 65536)
            if not data:
                raise AssertionError(f"{args[0]} exited before {stage}")
            output.extend(data)
            if b"\x1b[6n" in data:
                os.write(fd, b"\x1b[1;1R")
            if b"\x1b[c" in data:
                os.write(fd, b"\x1b[?62c")

    try:
        fcntl.ioctl(fd, termios.TIOCSWINSZ, struct.pack("HHHH", 45, 150, 0, 0))
        wait_for(ready, "resume")
        os.write(fd, b"\x1b[200~" + prompt.encode() + b"\x1b[201~")
        wait_for(prompt, "prompt echo")
        os.write(fd, b"\r")
        wait_for(reply, "reply")
        return screen()
    finally:
        os.close(fd)
        try:
            os.kill(pid, signal.SIGKILL)
        finally:
            os.waitpid(pid, 0)
