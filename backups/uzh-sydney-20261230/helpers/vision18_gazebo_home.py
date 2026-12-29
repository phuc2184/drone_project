#!/usr/bin/env python3
"""Vá quyền HOME cho Flightmare và evaluate của CHG-5C3B72 trên máy Ubuntu.
Chạy tại thư mục dự án bằng tài khoản desktop. Mặc định chỉ thử Docker.
--apply kiểm tra trước khi vá. --undo hoàn tác đúng bản đã vá.
"""
import argparse
import ast
import hashlib
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import tempfile

SRC = Path("VisionDepth-9D447C/research/uzh_repro/cli.py")
BACKUP = Path("uzh-host/CHG-5C3B72-home-v1/cli.py.before")
# ID shown in docker ps in the user's failed evaluation, NOT the old renderer image.
IMAGE = "c1bd01cdeb7c"
MARK = "# VISION18_PRIVATE_SIM_HOME_V1"
MOUNTS = (
    "/tmp/uzh-home:rw,nosuid,nodev,size=256m,mode=0700,uid={uid},gid={gid}",
    "/tmp/uzh-xdg:rw,nosuid,nodev,noexec,size=8m,mode=0700,uid={uid},gid={gid}",
)
DOCKER = ["/usr/bin/docker", "--host", "unix:///var/run/docker.sock"]
SMOKE = r"""
set -eo pipefail
umask 077
export HOME=/tmp/uzh-home
export ROS_HOME="$HOME/.ros" ROS_LOG_DIR="$HOME/.ros/log"
export ROS_MASTER_URI=http://127.0.0.1:11311 ROS_IP=127.0.0.1
export GAZEBO_MASTER_URI=http://127.0.0.1:11345 GAZEBO_MODEL_DATABASE_URI=""
unset ROS_HOSTNAME DISPLAY
for d in "$HOME" "$XDG_RUNTIME_DIR"; do
    stat -c '%n %u:%g %a' "$d"
    test "$(stat -c '%u:%g:%a' "$d")" = "$(id -u):$(id -g):700"
done
mkdir -p "$HOME/.gazebo" "$HOME/.rviz" "$ROS_LOG_DIR"
for d in "$HOME/.gazebo" "$HOME/.rviz" "$XDG_RUNTIME_DIR"; do
    printf 'ok\n' > "$d/write-test"
done
echo HOME_WRITE_PASS
source /opt/ros/noetic/setup.bash
source /ws/devel/setup.bash
export GAZEBO_PLUGIN_PATH="/ws/devel/lib${GAZEBO_PLUGIN_PATH:+:$GAZEBO_PLUGIN_PATH}"
printf '%s\n' '<sdf version="1.6"><world name="default"><gravity>0 0 -9.81</gravity></world></sdf>' > "$HOME/test.world"
roslaunch gazebo_ros empty_world.launch gui:=false paused:=true world_name:="$HOME/test.world" > "$HOME/physics.log" 2>&1 &
launcher=$!
trap 'kill -TERM "$launcher" 2>/dev/null || true' EXIT
end=$((SECONDS+35))
while (( SECONDS < end )); do
    kill -0 "$launcher" 2>/dev/null || break
    if timeout 3 rosservice list > "$HOME/services" 2>"$HOME/ros.err"; then
        n=$(grep -Ecx '/gazebo/(pause_physics|unpause_physics|set_model_state)' "$HOME/services" || true)
        if [[ "$n" == 3 ]]; then
            for s in pause_physics unpause_physics set_model_state; do
                echo "/gazebo/$s"
                timeout 4 rosservice type "/gazebo/$s"
            done
            echo GAZEBO_SERVICES_PASS
            exit 0
        fi
    fi
    sleep 1
done
echo GAZEBO_SERVICES_FAIL
tail -n 55 "$HOME/physics.log"
cat "$HOME/ros.err" 2>/dev/null || true
exit 5
"""


def check(ok, msg):
    if not ok:
        raise ValueError(msg)


def flags():
    values = []
    for spec in MOUNTS:
        values += ["--tmpfs", spec.format(uid=os.getuid(), gid=os.getgid())]
    return values + ["--env", "XDG_RUNTIME_DIR=/tmp/uzh-xdg"]


def draft(source):
    """Add flags before the existing Unity bind. Accept only the known launcher pattern."""
    check(MARK not in source, "Đã có dấu bản vá.")
    tree = ast.parse(source)
    functions = [f for f in ast.walk(tree) if isinstance(f, ast.FunctionDef) and f.name == "container"]
    check(len(functions) == 1, "Chưa xác định được đúng một hàm container().")
    fun = functions[0]
    params = [a.arg for a in fun.args.args]
    check(len(params) >= 2 and params[0] == "self", "Chữ ký container() đã thay đổi.")
    name = params[1]
    block = ast.get_source_segment(source, fun)
    for item in ("--user", "os.getuid()", "os.getgid()", "dst=/output", "data_generation/data:"):
        check(item in block, "Chưa nhận dạng launcher, thiếu " + item)
    check("/tmp/uzh-home" not in block and "/tmp/uzh-xdg" not in block,
          "Launcher đã có cấu hình HOME riêng. Không chèn mount trùng.")
    candidates = [stmt for stmt in fun.body if isinstance(stmt, ast.If)
                  and isinstance(stmt.test, ast.Name) and stmt.test.id == "unity"
                  and "command +=" in ast.get_source_segment(source, stmt)
                  and "flightrender/standalone" in ast.get_source_segment(source, stmt)]
    check(len(candidates) == 1, "Không tìm thấy đúng khối mount Unity.")
    where = candidates[0].lineno - 1
    lines = source.splitlines(keepends=True)
    indent = re.match(r"^[ \t]*", lines[where]).group()
    added = [MARK, f'if {name} and {name}[0] in ("evaluate", "flightmare"):',
             '    command += [']
    for spec in MOUNTS:
        spec = spec.replace("{uid}", "{os.getuid()}").replace("{gid}", "{os.getgid()}")
        added.append('        "--tmpfs", f"' + spec + '",')
    added += ['        "--env", "XDG_RUNTIME_DIR=/tmp/uzh-xdg",', '    ]']
    nl = "\r\n" if "\r\n" in source else "\n"
    lines.insert(where, "".join(indent + line + nl for line in added))
    result = "".join(lines)
    compile(result, str(SRC), "exec")
    return result


def docker_test(sudo):
    check(os.getuid() != 0, "Không chạy script bằng root.")
    docker = (["sudo", "-n", "--"] if sudo else []) + DOCKER
    image = subprocess.check_output(docker + ["image", "inspect", "--format", "{{.Id}}", IMAGE],
                                    text=True, timeout=15).strip()
    check(bool(re.fullmatch(r"sha256:" + IMAGE + r"[a-f0-9]{52}", image)), "Sai ID image.")
    print("Kiểm tra image", image, flush=True)
    cmd = docker + ["run", "--rm", "--pull", "never", "--init", "--network", "none",
                    "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
                    "--user", f"{os.getuid()}:{os.getgid()}", *flags(),
                    "--entrypoint", "/usr/bin/timeout", image, "-k", "4", "55",
                    "/bin/bash", "-c", SMOKE]
    p = subprocess.run(cmd, text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                       timeout=75, errors="replace")
    print(p.stdout, flush=True)
    lines = p.stdout.splitlines()
    check(p.returncode == 0 and "HOME_WRITE_PASS" in lines and "GAZEBO_SERVICES_PASS" in lines,
          f"Kiểm tra Docker chưa đạt (exit {p.returncode}). Chưa ghi bản vá.")


def save(path, old, new):
    mode = stat.S_IMODE(path.stat().st_mode)
    fn = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
            fn = Path(tmp.name)
            tmp.write(new)
            tmp.flush()
            os.fsync(tmp.fileno())
        fn.chmod(mode)
        check(path.read_bytes() == old, "Tệp nguồn vừa thay đổi. Dừng để giữ sửa đổi của bạn.")
        os.replace(fn, path)
    finally:
        if fn is not None:
            fn.unlink(missing_ok=True)
    check(path.read_bytes() == new, "Kiểm tra sau khi ghi thất bại.")
    print("SHA-256", hashlib.sha256(new).hexdigest(), path)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--docker-sudo", action="store_true", help="Dùng sudo -n riêng cho Docker")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--apply", action="store_true")
    group.add_argument("--undo", action="store_true")
    opt = parser.parse_args()
    check(os.geteuid() != 0, "Chỉ chạy Python bằng tài khoản desktop.")
    check(SRC.is_file() and not SRC.is_symlink(), "Hãy chạy trong ~/uav_environment_perception.")
    check(SRC.stat().st_uid == os.getuid(), "cli.py không thuộc tài khoản hiện tại.")
    before = SRC.read_bytes()
    if opt.undo:
        check(BACKUP.is_file() and not BACKUP.is_symlink(), "Thiếu bản sao lưu.")
        original = BACKUP.read_bytes()
        check(before == draft(original.decode()).encode(),
              "cli.py đã có thay đổi khác. Dừng để tránh ghi đè.")
        save(SRC, before, original)
        print("UNDO_PASS")
        return
    patched = MARK.encode() in before
    if patched:
        check(BACKUP.is_file() and not BACKUP.is_symlink()
              and draft(BACKUP.read_bytes().decode()).encode() == before,
              "Bản hiện tại có dấu sửa nhưng khác bản dự kiến. Dừng.")
    elif opt.apply:
        after = draft(before.decode()).encode()
    docker_test(opt.docker_sudo)
    if not opt.apply:
        print("Chỉ thử nghiệm. Chưa sửa cli.py.")
        return
    if patched:
        print("PATCH_ALREADY_APPLIED")
        return
    BACKUP.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    if not BACKUP.exists():
        with BACKUP.open("xb") as dst:
            dst.write(before)
    check(not BACKUP.is_symlink() and BACKUP.read_bytes() == before, "Bản sao lưu cũ khác cli.py. Dừng.")
    save(SRC, before, after)
    print("PATCH_APPLIED | backup", BACKUP)


if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError, SyntaxError, subprocess.SubprocessError) as e:
        print("STOP |", str(e).splitlines()[0][:350], file=sys.stderr)
        sys.exit(2)
