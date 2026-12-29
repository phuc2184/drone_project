#!/usr/bin/env python3
"""Menu desktop cho chế độ mô phỏng UZH. Cài bằng python3 -I demo_uzh_menu.py --install."""
import argparse
import fcntl
import html
import os
import re
import shutil
import subprocess as sp
import sys
import tempfile
import threading
import time
from pathlib import Path

HOME = Path.home()
ROOT = HOME / "uav_environment_perception"
HELPER = HOME / "Downloads/vision18_x11.py"
LAUNCH = ROOT / "tools/uzh-repro"
APP = HOME / ".local/bin/demo_uzh_menu.py"
DESKTOP = HOME / ".local/share/applications/demo-drone-uzh-menu.desktop"
STATE = HOME / ".local/state/demo-uzh-menu"
PYTHON = "/usr/bin/python3"
TITLE = "Demo Drone UZH – Menu"
SUDO = ["/usr/bin/sudo"]
DOCKER = SUDO + ["-n", "--", "/usr/bin/docker", "--host", "unix:///var/run/docker.sock"]
OPTIONS = {"1": ("evaluate", "Demo tự bay · quick"), "2": ("flightmare", "Mô phỏng tương tác")}


def check(ok, msg):
    if not ok:
        raise RuntimeError(msg)


def install():
    # No overwrites. Neither user's original script nor any UZH source is an install target.
    check(not re.search(r'["\\`$%\n\r]', str(APP)), "Đường dẫn HOME không phù hợp với tệp desktop.")
    desktop = f"""[Desktop Entry]
Type=Application
Name={TITLE}
Comment=Mở Flightmare hoặc chạy bài đánh giá UZH
Exec={PYTHON} -I "{APP}"
Terminal=true
Icon=applications-science
Categories=Science;
StartupNotify=false
"""
    entries = [(APP, Path(__file__).read_bytes(), 0o700), (DESKTOP, desktop.encode(), 0o644)]
    for path, data, _ in entries:
        check(not path.is_symlink() and (not path.exists() or
              (path.is_file() and path.read_bytes() == data)), "Giữ nguyên tệp khác đã có ở "+str(path))
    for path, data, mode in entries:
        path.parent.mkdir(parents=True, exist_ok=True)
        if not path.exists():
            with path.open("xb") as f:
                f.write(data)
            path.chmod(mode)
        print(path)
    print("Đã cài. Nhấn Super và tìm", TITLE)


def ui(*opts, **kw):
    return sp.Popen(["zenity", "--title="+TITLE, "--width=430", *opts], **kw)


def note(msg, error=False):
    print(msg, flush=True)
    ui("--error" if error else "--info", "--text="+html.escape(msg)).wait()


def auth():
    print("Nếu sudo yêu cầu, nhập mật khẩu Ubuntu trong Terminal này.", flush=True)
    return sp.run(SUDO+["-v"]).returncode == 0


def stop_owned(proc, stage, session):
    # Never select with docker ps | head or stop a different launcher's workload.
    check(re.fullmatch("[a-f0-9]{16}", session), "Chưa nhận được mã phiên từ launcher. Hãy chờ khởi động.")
    name = "uzh-"+session
    check(auth(), "Xác thực thất bại. Chưa dừng phiên.")
    if proc.poll() is not None:
        return False
    fmt = ('{{.Id}} {{.Name}} {{.HostConfig.NetworkMode}} '
           '{{index .Config.Labels "org.vision.uzh-repro.session"}} {{join .Args " "}}')
    args = ["container","inspect","--format",fmt,name]
    info = sp.check_output(DOCKER+args, text=True, timeout=12).strip().split()
    check(len(info)>=5 and re.fullmatch("[a-f0-9]{64}", info[0])
          and info[1:4]==["/"+name,"none",session] and stage in info[4:],
          "Container không khớp phiên mô phỏng. Không gửi lệnh dừng.")
    if proc.poll() is not None:
        return False
    print("Dừng đúng phiên", name, flush=True)
    sp.run(DOCKER+["container","stop","--time","10",info[0]],check=True,timeout=30)
    return True


def monitor(stage, label):
    if not auth():
        note("Xác thực không thành công. Chưa mở mô phỏng.", True)
        return
    outdir = Path(tempfile.mkdtemp(prefix=time.strftime("%Y%m%d-%H%M%S-")+stage+"-", dir=STATE))
    logfile = outdir / "console.log"
    cmd = [PYTHON,"-I","-u",str(HELPER),"--docker-sudo",stage]
    print("Log", logfile, flush=True)
    sessions = set()
    # Same login session for Docker sudo. Each simulation has its own process group.
    p = sp.Popen(cmd, cwd=ROOT, env=dict(os.environ, PYTHONUNBUFFERED="1"), process_group=0,
                 stdin=sp.DEVNULL, stdout=sp.PIPE, stderr=sp.STDOUT, text=True, errors="replace")
    def relay():
        log = None
        try:
            log = logfile.open("x")
        except OSError as exc:
            print("Không tạo được log bổ sung", exc)
        try:
            for line in p.stdout:
                print(line, end="", flush=True)
                m = re.search(r"Phiên\s+([0-9a-f]{16})\s+·\s+log\s+.*-"+stage+r"-\1\s*$",line)
                if m:
                    sessions.add(m[1])
                if log:
                    try:
                        log.write(line)
                        log.flush()
                    except OSError as exc:
                        print("Lỗi ghi log bổ sung", exc)
                        log = None
        finally:
            if log:
                log.close()
    thread = threading.Thread(target=relay,daemon=True)
    thread.start()
    stopped = False
    while p.poll() is None:
        dialog = ui("--progress","--pulsate","--auto-close","--cancel-label=Dừng phiên",
                    "--text="+label+"\nXem thông tin trong Terminal. Giữ Terminal mở.",
                    stdin=sp.PIPE)
        try:
            while p.poll() is None and dialog.poll() is None:
                time.sleep(0.25)
        except KeyboardInterrupt:
            pass
        finally:
            dialog.stdin.close()
            try:
                dialog.wait(timeout=2)
            except sp.TimeoutExpired:
                dialog.terminate()
                dialog.wait()
        if p.poll() is not None:
            break
        if dialog.returncode not in (0,1,-15,-2,130):
            print("Zenity gặp lỗi. Đang chờ phiên kết thúc, giữ Terminal mở.",flush=True)
            p.wait()
            break
        if ui("--question","--default-cancel","--ok-label=Dừng phiên","--cancel-label=Tiếp tục",
              "--text=Bạn muốn dừng phiên này? Lượt đánh giá đang dở có thể ghi FAIL.").wait()!=0:
            continue
        if p.poll() is not None:
            break
        try:
            check(len(sessions)==1,"Chưa xác nhận được duy nhất một mã phiên. Chờ dòng Phiên trong Terminal rồi thử lại.")
            stopped = stop_owned(p, stage, next(iter(sessions))) or stopped
            p.wait(timeout=15)
        except (RuntimeError,OSError,sp.SubprocessError) as exc:
            if p.poll() is None:
                note("Chưa xác nhận đã dừng. "+str(exc),True)
    code = p.wait()
    thread.join(timeout=3)
    result = ("Đã dừng theo yêu cầu." if stopped else
              ("Lệnh đã kết thúc." if code==0 else "Lệnh kết thúc với mã "+str(code)+". Xem kết quả trong Terminal."))
    note(label+"\n"+result+"\nLog menu ở "+str(logfile),bool(code and not stopped))


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--install",action="store_true",help="Thêm biểu tượng riêng trong danh sách ứng dụng")
    args=parser.parse_args()
    check(os.geteuid()!=0,"Dùng tài khoản thường. Không chạy Python bằng sudo.")
    check(sys.version_info>=(3,11),"Cần Python 3.11 hoặc mới hơn.")
    check(shutil.which("zenity"),"Thiếu Zenity. Cài gói zenity trên Ubuntu rồi thử lại.")
    check(HELPER.is_file(),"Thiếu "+str(HELPER))
    check(LAUNCH.is_file() and os.access(LAUNCH, os.X_OK),"Kiểm tra "+str(LAUNCH))
    os.umask(0o077)
    if args.install:
        install()
        return
    STATE.mkdir(parents=True,exist_ok=True,mode=0o700)
    with (STATE/"menu.lock").open("a") as lock:
        try:
            fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:
            note("Menu đã mở. Quay lại cửa sổ đang chạy.")
            return
        while True:
            dialog=ui("--list","--height=270","--column=Mã","--column=Chức năng","--print-column=1",
                      "--ok-label=Mở","--cancel-label=Thoát","--text=Nút Dừng hiện khi phiên đang chạy.",
                      "1",OPTIONS["1"][1],"2",OPTIONS["2"][1],stdout=sp.PIPE,text=True)
            key=dialog.communicate()[0].strip()
            if dialog.returncode!=0:
                break
            if key in OPTIONS:
                monitor(*OPTIONS[key])


if __name__=="__main__":
    try:
        main()
    except KeyboardInterrupt:
        sys.exit(130)
    except (OSError,RuntimeError,sp.SubprocessError) as exc:
        sys.exit("DỪNG · "+str(exc))
