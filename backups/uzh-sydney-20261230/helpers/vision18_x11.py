#!/usr/bin/env python3
"""Run one Vision18 stage on the current X11/XWayland display.
Run as the logged-in desktop user from the project root. No source edits.
"""
import argparse
import contextlib
import os
from pathlib import Path
import re
import stat
import subprocess as sp
import sys
import tempfile


class Blocked(Exception):
    pass


def say(message):
    print(message, flush=True)


def authority(env):
    if env.get("XAUTHORITY"):
        candidate = Path(env["XAUTHORITY"])
    else:
        candidate = Path.home() / ".Xauthority"
        if not candidate.is_file():
            candidate = Path("/run/user") / str(os.getuid()) / "gdm/Xauthority"
    if not candidate.is_file():
        raise Blocked("Không có tệp Xauthority. Mở Terminal mới trên desktop đang đăng nhập, chạy lại bằng tài khoản đó.")
    meta = candidate.stat()
    if meta.st_uid != os.getuid() or not os.access(candidate, os.R_OK):
        raise Blocked("Tệp Xauthority không thuộc tài khoản desktop hiện tại hoặc không đọc được.")
    return candidate.resolve()


def xauth(args, env, stdin=b""):
    p = sp.run(["/usr/bin/xauth", *args], input=stdin, stdout=sp.PIPE,
               stderr=sp.PIPE, timeout=10, env=env)
    if p.returncode:
        raise Blocked("xauth không đọc hoặc ghi được tệp xác thực. Kiểm tra quyền và phiên đồ họa.")
    return p.stdout


def get_cookie(display, env):
    # Ask xauth only about this DISPLAY. Never log xauth output or include keys in argv.
    data = xauth(["list", display], env)
    lines = [line.split() for line in data.splitlines() if line.strip()]
    keys = {f[2].lower() for f in lines if len(f) == 3 and f[1] == b"MIT-MAGIC-COOKIE-1"
            and re.fullmatch(b"[0-9a-fA-F]{32}", f[2])}
    say(f"DISPLAY={display} | bản ghi khớp={len(lines)} | cookie MIT phân biệt={len(keys)}")
    if not keys:
        raise Blocked("Không tìm thấy cookie MIT cho màn hình này. Kiểm tra DISPLAY và XAUTHORITY trong Terminal của desktop.")
    if len(keys) > 1:
        raise Blocked("Có nhiều cookie MIT khác nhau cho cùng DISPLAY. Không tự chọn. Hãy mở Terminal mới ngay trên desktop đang sử dụng.")
    return keys.pop()


def probe(env):
    if Path("/usr/bin/xdpyinfo").is_file():
        cmd = ["/usr/bin/xdpyinfo"]
    elif Path("/usr/bin/xset").is_file():
        cmd = ["/usr/bin/xset", "q"]
    else:
        # Ubuntu desktops normally ship libX11 even without x11-utils.
        cmd = [sys.executable, "-I", "-c",
               "import ctypes as c; x=c.CDLL('libX11.so.6'); x.XOpenDisplay.restype=c.c_void_p; "
               "p=x.XOpenDisplay(None); p and x.XCloseDisplay(c.c_void_p(p)); raise SystemExit(0 if p else 1)"]
    p = sp.run(cmd, env=env, stdin=sp.DEVNULL, stdout=sp.DEVNULL, stderr=sp.DEVNULL, timeout=8)
    if p.returncode:
        raise Blocked("Không mở được màn hình X11 cục bộ với tệp tạm. Chưa gọi Docker.")


def display_number(value):
    m = re.fullmatch(r"(?:unix)?(:[0-9]+)(?:\.0)?", value)
    if not m:
        raise Blocked("Cần DISPLAY cục bộ của Terminal desktop, ví dụ :0 hoặc :1. Không tự gán DISPLAY.")
    return m.group(1)


@contextlib.contextmanager
def temporary_auth(env, display, base):
    with tempfile.TemporaryDirectory(prefix="vision18-x11-", dir=base) as tmp:
        name = Path(tmp) / "Xauthority"
        name.touch(mode=0o600)
        clean = dict(env, XAUTHORITY=str(name), DISPLAY=display)
        key = get_cookie(display, env)
        xauth(["-q"], clean, b"add " + display.encode("ascii") + b" MIT-MAGIC-COOKIE-1 " + key + b"\n")
        if stat.S_IMODE(name.stat().st_mode) != 0o600:
            raise Blocked("Quyền tệp tạm khác 0600.")
        entries = xauth(["nlist", display], clean).splitlines()
        if len(entries) != 1 or not entries[0].lower().rstrip().endswith(key):
            raise Blocked("Không xác nhận được đúng một bản ghi X11 cục bộ trong tệp tạm.")
        yield clean


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("stage", choices=["check", "renderer", "flightmare", "evaluate"], nargs="?", default="check")
    parser.add_argument("--docker-sudo", action="store_true", help="Chuyển cờ --docker-sudo cho launcher sau khi bạn đã chạy sudo -v")
    opts = parser.parse_args()
    if os.geteuid() == 0:
        raise Blocked("Không chạy Python bằng sudo. Chỉ Docker dùng sudo qua launcher.")
    launcher = Path.cwd() / "tools/uzh-repro"
    if opts.stage != "check" and (not launcher.is_file() or not os.access(launcher, os.X_OK)):
        raise Blocked("Chạy từ thư mục ~/uav_environment_perception có tools/uzh-repro.")
    env = os.environ.copy()
    display = display_number(env.get("DISPLAY", ""))
    sock = Path("/tmp/.X11-unix") / ("X" + display[1:])
    if not sock.is_socket():
        raise Blocked(f"Thiếu socket {sock}. Kiểm tra phiên X11 hoặc XWayland trên desktop.")
    if not Path("/usr/bin/xauth").is_file():
        raise Blocked("Không có /usr/bin/xauth trên host.")
    env["XAUTHORITY"] = str(authority(env))
    runtime = Path("/run/user") / str(os.getuid())
    base = runtime if runtime.is_dir() and runtime.stat().st_uid == os.getuid() and os.access(runtime, os.W_OK) else Path("/tmp")
    with temporary_auth(env, display, base) as clean:
        probe(clean)
        say("X11_HOST_PASS | Mở được màn hình với một bản ghi tạm. Unity cần được kiểm tra riêng.")
        if opts.stage == "check":
            return 0
        cmd = [str(launcher)]
        if opts.docker_sudo:
            cmd.append("--docker-sudo")
        cmd.append(opts.stage)
        if opts.stage == "evaluate":
            cmd.extend(["--profile", "quick"])
        say("Chạy " + " ".join(cmd))
        return sp.run(cmd, env=clean).returncode


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Blocked as exc:
        print(f"X11_BLOCKED | {exc}", file=sys.stderr)
        sys.exit(2)
    except sp.TimeoutExpired:
        print("X11_BLOCKED | Kiểm tra X11 quá hạn.", file=sys.stderr)
        sys.exit(2)
    except OSError as exc:
        print(f"X11_BLOCKED | {exc.strerror}", file=sys.stderr)
        sys.exit(2)
    except KeyboardInterrupt:
        sys.exit(130)
