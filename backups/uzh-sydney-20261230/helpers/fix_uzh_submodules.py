"""Patch only the full Docker stage, preserving the earlier dependency layers."""
import sys, os, tempfile, hashlib, shutil
from pathlib import Path
old = """        if not path.exists():
            path.mkdir()
            git(path, "init", "-q")"""
new = """        if path.is_symlink():
            raise ValueError("Refusing symlink: " + str(path))
        path.mkdir(exist_ok=True)
        if not (path / ".git").exists():
            if any(path.iterdir()):
                raise ValueError("Nonempty non-Git directory: " + str(path))
            git(path, "init", "-q")"""
anchor = "RUN python3 /opt/repro/provenance.py fetch /ws/src > /opt/repro/source-commits.json"
mark = "# UZH-FIX empty nested Git checkouts v1"
patch = f'''{mark}
RUN <<'UZHFIX'
set -eu
python3 - <<'PYFIX'
from pathlib import Path
p = Path("/opt/repro/provenance.py")
s = p.read_text()
old = {old!r}
new = {new!r}
if s.count(old) != 1:
    raise SystemExit("Unexpected provenance.py")
s = s.replace(old, new)
compile(s, str(p), "exec")
p.write_text(s)
PYFIX
UZHFIX
'''
def main():
    if len(sys.argv)!=2 or sys.argv[1] not in ("--apply","--check","--rollback"):
        raise SystemExit("Use --check, --apply or --rollback")
    root = Path("VisionDepth-9D447C/research/uzh_repro")
    d = root / "Dockerfile"
    p = root / "provenance.py"
    if d.is_symlink() or p.is_symlink():
        raise SystemExit("Unexpected symlink")
    s = d.read_text()
    b = Path("uzh-host") / "backup-submodules-v1" / "Dockerfile"
    if sys.argv[1]=="--rollback":
        before=b.read_text()
        if s != before.replace(anchor,patch+anchor,1):
            raise SystemExit("Dockerfile changed or patch absent. No overwrite.")
        result=before
    else:
        if patch+anchor in s:
            print("Already patched")
            return
        src=p.read_text()
        if (mark in s or s.count(anchor)!=1 or src.count(old)!=1 or
            "FROM learning AS full" not in s.split(anchor)[0] or
            'git(path, "rev-parse", "HEAD") != commit' not in src):
            raise SystemExit("Source differs. No changes.")
        compile(src.replace(old,new),str(p),"exec")
        result=s.replace(anchor,patch+anchor,1)
        if sys.argv[1]=="--check":
            print("Source matched. No changes.")
            return
        b.parent.mkdir(parents=True,exist_ok=True)
        if not b.exists():
            with b.open("xb") as out:
                out.write(d.read_bytes())
        if b.read_bytes()!=d.read_bytes():
            raise SystemExit("Backup differs. No overwrite.")
    with tempfile.NamedTemporaryFile("w",dir=root,delete=False) as out:
        out.write(result)
    shutil.copymode(d,out.name)
    os.replace(out.name,d)
    print("PATCH PASS" if sys.argv[1]=="--apply" else "ROLLBACK PASS", hashlib.sha256(d.read_bytes()).hexdigest())
if __name__=="__main__":
    main()
