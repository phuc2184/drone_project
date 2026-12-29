#!/usr/bin/env python3
"""CHG-2C91A7: export the two local UZH images, never load, run, tag or delete.
Usage from ~/uav_environment_perception: python3 -I ~/Downloads/uzh_backup_images.py
Optional --backup PATH = existing backup package directory. --verify PATH = new image subdir.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time

ENGINE = ['/usr/bin/docker', '--host', 'unix:///var/run/docker.sock']
GIB = 1024 ** 3
TAR = 'uzh-images.tar'
META = 'images.json'
SUM = 'SHA256SUMS'
ID = re.compile(r'sha256:[a-f0-9]{64}')
REPOS = ('uzh-full', 'uzh-learning')


def require(ok, msg):
    if not ok:
        raise ValueError(msg)


def digest(data):
    return hashlib.sha256(data).hexdigest()


def filehash(p):
    h = hashlib.sha256()
    with p.open('rb') as f:
        for b in iter(lambda: f.read(4*1024*1024), b''):
            h.update(b)
    return h.hexdigest()


def run_id(folder, modes):
    found = set()
    for line in (folder/'commands.jsonl').read_text().splitlines():
        row = json.loads(line)
        a = row.get('argv') or []
        if row.get('event') != 'start' or 'run' not in a or not any(Path(v).name=='docker' for v in a):
            continue
        for i,v in enumerate(a[:-1]):
            if ID.fullmatch(v) and i > a.index('run') and a[i+1] in modes:
                found.add(v)
    require(len(found)==1, 'Không tìm được duy nhất một ID chạy thật ở '+str(folder))
    return found.pop()


def choose(runs):
    # The most recent completed evaluation with metrics. Do not fall back if its ID is missing.
    fs = sorted(x for x in runs.glob('*-evaluate-*') if (x/'metrics.json').is_file())
    require(fs, 'Thiếu metrics.json của evaluate trong '+str(runs))
    full = fs[-1]
    metrics = json.loads((full/'metrics.json').read_text())
    hz = metrics.get('active_real_hz')
    require(isinstance(hz,(int,float)) and hz > 0 and metrics.get('valid_forwards',0)>0,
            'Lượt evaluate mới nhất có metrics chưa đủ bằng chứng. Cần kiểm tra lại.')
    candidates = [('20261228T184901Z-sydney-c1-inference-cc99000a1ce847fb',{'sydney'}),
                  ('20261228T184852Z-checkpoint-9da0df62cb9d472b',{'checkpoint'}),
                  ('20261228T184840Z-gpu-test-a9468ce227274d4e',{'gpu'})]
    learning = {}
    for name, modes in candidates:
        folder = runs/name
        if (folder/'commands.jsonl').is_file():
            try:
                learning[name] = run_id(folder,modes)
            except ValueError:
                continue
    require(len(set(learning.values()))==1,'Thiếu ID uzh-learning hoặc các lượt giai đoạn 1 không thống nhất.')
    l_id = next(iter(learning.values()))
    require(l_id.startswith('sha256:0b372536534e'), 'ID learning khác ảnh giai đoạn 1 trong log.')
    print('Phiên đối chứng',full.name,'· wall Hz',hz,flush=True)
    return [(full.name,run_id(full,{'evaluate'})),(next(iter(learning)),l_id)]


def docker():
    for prefix in ([],['sudo','-n','--']):
        cmd = prefix+ENGINE
        if subprocess.run(cmd+['version','--format','{{.Server.Version}}'],
                          stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL).returncode==0:
            return cmd
    raise ValueError('Chưa truy cập được Docker. Xác thực sudo -v tại cùng terminal rồi chạy lại.')


def inspect(cmd, ident):
    return json.loads(subprocess.check_output(cmd+['image','inspect',ident]))[0]


def resolve(cmd, selected):
    result=[]
    for repo,(source,ident) in zip(REPOS,selected):
        m=inspect(cmd,ident)
        tags=[t for t in m.get('RepoTags') or [] if re.fullmatch(repo+r':[a-f0-9]{20}',t)]
        require(m['Id']==ident and len(tags)==1, 'Không xác định được thẻ duy nhất cho '+ident+' '+str(tags))
        tag=tags[0]
        require(inspect(cmd,tag)['Id']==ident,'Thẻ đã đổi '+tag)
        require(m['Size']>0 and m['RootFS']['Layers'],'Thiếu kích thước hoặc lớp dữ liệu.')
        print(tag,ident,flush=True)
        result.append(dict(tag=tag,id=ident,run=source,bytes=m['Size'],layers=m['RootFS']['Layers']))
    return result


def normalize(s):
    return s.removeprefix('docker.io/').removeprefix('library/')


def archive_check(p, records):
    # Validate both the classic docker-save manifest and Docker 29 / containerd indexes.
    with tarfile.open(p,'r:') as tf:
        files={}
        for m in tf:
            key=m.name.removeprefix('./')
            if m.isfile():
                require(key not in files and m.offset_data+m.size <= p.stat().st_size,'TAR bị cắt hoặc trùng tệp '+key)
                files[key]=m
        def raw(key):
            m=files[key.removeprefix('./')]
            require(m.size<=64*1024*1024,'Metadata quá lớn')
            return tf.extractfile(m).read()
        def obj(key):
            return json.loads(raw(key))
        def blob(d):
            require(ID.fullmatch(d) is not None,'Digest lạ')
            key='blobs/sha256/'+d.split(':')[1]
            data=raw(key)
            require('sha256:'+digest(data)==d,'Digest metadata sai '+key)
            return json.loads(data)
        def connected(d,cfg,level=0):
            if level>4:
                return False
            doc=blob(d)
            if doc.get('config',{}).get('digest')==cfg:
                return True
            return any(connected(x['digest'],cfg,level+1) for x in doc.get('manifests',[])
                       if 'blobs/sha256/'+x['digest'].split(':')[-1] in files)
        entries=obj('manifest.json')
        tags=[normalize(t) for e in entries for t in (e.get('RepoTags') or [])]
        require(len(records)==2 and sorted(tags)==sorted(x['tag'] for x in records),
                'TAR phải chứa đúng hai thẻ đã chọn.')
        for repo,rec in zip(REPOS,records):
            tag,ident=rec['tag'],rec['id']
            require(re.fullmatch(repo+r':[0-9a-f]{20}',tag) and ID.fullmatch(ident),'Thẻ hoặc ID không hợp lệ')
            e=next(x for x in entries if tag in [normalize(t) for t in x.get('RepoTags') or []])
            cfg_bytes=raw(e['Config'])
            cfg='sha256:'+digest(cfg_bytes)
            require(json.loads(cfg_bytes)['rootfs']['diff_ids']==rec['layers'],'Sai danh sách lớp '+tag)
            require(len(e['Layers'])==len(rec['layers']) and all(
                files[k.removeprefix('./')].size>0 for k in e['Layers']),'Thiếu lớp '+tag)
            if ident!=cfg:
                index=obj('index.json')
                roots=[x for x in index['manifests'] if x['digest']==ident]
                require(roots and connected(ident,cfg),'Không khớp ID OCI '+tag)
                names=[x.get('annotations',{}).get('io.containerd.image.name') for x in roots]
                require(not any(names) or tag in [normalize(t) for t in names if t],'Sai tag OCI '+tag)
            print('Đã đối chiếu ID, cấu hình và danh sách lớp',tag,flush=True)


def verify(where):
    sums=(where/SUM).read_text().splitlines()
    require(len(sums)==2,'Manifest không hợp lệ')
    for name,entry in zip([META,TAR],sums):
        require(not (where/name).is_symlink() and (where/name).is_file(),'Thiếu '+name)
        require(filehash(where/name)+'  '+name==entry,'SHA-256 sai '+name)
    archive_check(where/TAR,json.loads((where/META).read_text())['images'])


def export(cmd,records,base):
    space=shutil.disk_usage(base).free
    need=sum(m['bytes'] for m in records)
    print('Dung lượng trống %.2f GiB · tổng kích thước Docker báo %.2f GiB' % (space/GIB,need/GIB),flush=True)
    require(space>need+2*GIB,'Chưa đủ chỗ theo ước tính và phần dự phòng 2 GiB.')
    work=Path(tempfile.mkdtemp(prefix='uzh-docker-'+time.strftime('%Y%m%d-%H%M%S')+'-',dir=base))
    print('Thư mục mới',work,flush=True)
    (work/'INCOMPLETE').touch()
    try:
        payload={'images':records,'archive':TAR,'timestamp':time.strftime('%Y-%m-%dT%H:%M:%S%z'),
                 'scope':'Docker image save. No restore attempted.'}
        (work/META).write_text(json.dumps(payload,indent=2)+'\n')
        h=hashlib.sha256()
        with (work/TAR).open('xb') as dest:
            with subprocess.Popen(cmd+['image','save']+[m['tag'] for m in records],stdout=subprocess.PIPE) as proc:
                try:
                    last=time.monotonic()
                    while True:
                        chunk=proc.stdout.read(4*1024*1024)
                        if not chunk:
                            break
                        dest.write(chunk)
                        h.update(chunk)
                        if time.monotonic()-last>10:
                            print('Đã ghi %.2f GiB' % (dest.tell()/GIB),flush=True)
                            require(shutil.disk_usage(work).free>GIB,'Sắp hết dung lượng')
                            last=time.monotonic()
                    require(proc.wait()==0 and dest.tell()>0,'Docker save thất bại')
                finally:
                    proc.stdout.close()
            dest.flush()
            os.fsync(dest.fileno())
        # No new sudo needed after the export. Verify IDs against the saved bytes.
        (work/SUM).write_text(filehash(work/META)+'  '+META+'\n'+h.hexdigest()+'  '+TAR+'\n')
        print('Đang đọc lại toàn bộ TAR để đối chiếu SHA-256 và ID...',flush=True)
        verify(work)
        (work/'INCOMPLETE').unlink()
        print('EXPORT_VERIFIED · 2 images · SHA256 OK\n'+str(work))
        print('Kiểm tra lại bằng lệnh\npython3 -I '+shlex.quote(str(Path(__file__).resolve()))+' --verify '+shlex.quote(str(work)))
    except BaseException:
        print('Bản xuất chưa hoàn tất, giữ lại để kiểm tra tại',work,file=sys.stderr)
        raise


def main():
    p=argparse.ArgumentParser(description=__doc__)
    mode=p.add_mutually_exclusive_group()
    mode.add_argument('--backup',type=Path)
    mode.add_argument('--verify',type=Path)
    mode.add_argument('--plan',action='store_true')
    args=p.parse_args()
    os.umask(0o077)
    require(os.geteuid()!=0,'Chạy Python bằng tài khoản thường.')
    if args.verify:
        require(not (args.verify/'INCOMPLETE').exists(),'Gói có cờ INCOMPLETE')
        verify(args.verify)
        print('EXPORT_VERIFIED · 2 images · SHA256 OK')
        return
    root=Path.cwd().resolve()
    runs=root/'VisionDepth-9D447C/changes/CHG-5C3B72/runs'
    selected=choose(runs)
    cmd=docker()
    records=resolve(cmd,selected)
    if args.plan:
        return
    if args.backup:
        base=args.backup
    else:
        s=input('Dán đường dẫn thư mục chứa gói sao lưu đã xác minh (để trống để dừng) > ').strip()
        require(s,'Chưa chọn nơi lưu.')
        base=Path(s.strip('"').strip("'"))
    base=base.expanduser().resolve(strict=True)
    require(base.is_dir() and base!=root and root not in base.parents and base.stat().st_uid==os.getuid(),
            'Dùng thư mục thuộc tài khoản của bạn bên ngoài dự án.')
    export(cmd,records,base)


if __name__=='__main__':
    try:
        main()
    except (Exception,KeyboardInterrupt) as e:
        sys.exit('DỪNG · '+type(e).__name__+' '+str(e))
