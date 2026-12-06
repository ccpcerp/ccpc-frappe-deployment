"""Hosted-only real LVM test using a newly allocated private loop file.

No existing VG/PV selection, host disks, production configuration or data.
Only the unique fixture VG may be removed. No force removal of a device.
"""
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import tempfile
import uuid
from storage_identity import verify_lvm_device, verify_linear_lv
from boot_evidence import verify_boot_mount
from sites_storage_review import dev


def run(*args):
    p = subprocess.run(args, capture_output=True, text=True, timeout=40,
                       env={"PATH":"/usr/sbin:/usr/bin:/sbin:/bin","LC_ALL":"C"})
    if p.returncode:
        raise RuntimeError("Fixture command failed: "+args[0]+": "+p.stderr[-1500:])
    return p.stdout.strip()


def reject(fn):
    try:
        fn()
    except (RuntimeError, OSError):
        return
    raise AssertionError("Wrong fixture identity accepted")


def main():
    assert os.geteuid()==0 and os.environ.get("GITHUB_ACTIONS")=="true"
    assert os.environ.get("RUNNER_ENVIRONMENT")=="github-hosted"
    assert Path("/proc/self/ns/mnt").readlink()!=Path("/proc/1/ns/mnt").readlink()
    for row in Path("/proc/self/mountinfo").read_text().splitlines():
        f=row.split()
        assert not any(x.startswith("shared:") for x in f[6:f.index("-")])
    with tempfile.TemporaryDirectory(prefix="ccpc-lvm-ci-") as tmp:
        root=Path(tmp)
        image=root/"fresh.img"
        with image.open("xb") as f:
            f.truncate(192*1024**2)
        mount=root/"sites"; mount.mkdir()
        vg="ccpcci"+uuid.uuid4().hex
        lv="sites"
        loop=run("losetup","--find","--show",str(image))
        assert re.fullmatch(r"/dev/loop[0-9]+",loop)
        assert run("losetup","--noheadings","--output","BACK-FILE",loop)==str(image)
        assert stat.S_ISBLK(Path(loop).stat().st_mode)
        # All LVM commands limited to the exact freshly allocated loop device.
        config='devices { use_devicesfile=0 filter=["a|^'+loop+'$|","r|.*|"] global_filter=["a|^'+loop+'$|","r|.*|"] } backup { backup=0 archive=0 }'
        def lvm(command,*args):
            return run(command,"--devices",loop,"--config",config,*args)
        pv=False; group=False; volume=False; mounted=False
        try:
            lvm("pvcreate","--yes",loop); pv=True
            lvm("vgcreate",vg,loop); group=True
            lvm("lvcreate","--yes","--type","linear","--size","64M","--name",lv,vg); volume=True
            block=Path("/dev")/vg/lv
            run("udevadm","settle","--timeout=15")
            report=json.loads(lvm("lvs","--readonly","--reportformat","json",
                        "-o","vg_uuid,lv_uuid,lv_attr,segtype,devices",vg+"/"+lv))
            rows=report["report"][0]["lv"]
            assert len(rows)==1
            row=rows[0]
            assert row["segtype"]=="linear" and row["devices"].strip()==loop+"(0)"
            assert row["lv_attr"].startswith("-w")
            vgid,lvid=row["vg_uuid"],row["lv_uuid"]
            d=verify_lvm_device(block,vgid,lvid)
            slaves=list((Path("/sys/dev/block")/d/"slaves").iterdir())
            assert len(slaves)==1
            assert (slaves[0]/"dev").read_text().strip()==(Path("/sys/class/block")/Path(loop).name/"dev").read_text().strip()
            wrong=("A" if lvid[0]!="A" else "B")+lvid[1:]
            reject(lambda:verify_lvm_device(block,vgid,wrong))
            reject(lambda:verify_lvm_device(loop,vgid,lvid))
            pr=json.loads(lvm("pvs","--readonly","--reportformat","json",
                              "--units","s","--nosuffix","-o","pv_uuid,pe_start",loop))
            pvr=pr["report"][0]["pv"]
            assert len(pvr)==1
            from decimal import Decimal
            pe=Decimal(pvr[0]["pe_start"])
            assert pe==int(pe) and pe>0
            offset=int(pe)
            pvid=pvr[0]["pv_uuid"]
            sectors=64*1024**2//512
            assert verify_linear_lv(block,loop,vgid,lvid,pvid,offset,sectors)==d
            wrongpv=("A" if pvid[0]!="A" else "B")+pvid[1:]
            reject(lambda:verify_linear_lv(block,loop,vgid,lvid,wrongpv,offset,sectors))
            reject(lambda:verify_linear_lv(block,loop,vgid,lvid,pvid,offset+1,sectors))
            reject(lambda:verify_linear_lv(block,loop,vgid,lvid,pvid,offset,sectors-1))
            print("PASS: Actual exact linear mapping, scoped PV UUID and offset/length; wrong PV/offset/size rejected",flush=True)
            run("mkfs.ext4","-q",str(block))
            fsid=run("blkid","-p","-s","UUID","-o","value",str(block))
            run("mount","-t","ext4","-o","nosuid,nodev",str(block),str(mount)); mounted=True
            assert verify_boot_mount(mount,block,("/",root),fsid)==d
            assert dev(mount)==d
            from storage_identity import StorageGuard, process_identity
            from boot_identity import digest
            scope=dict(schema=1,sites=str(mount),block=str(block),pv=loop,vg_uuid=vgid,
                       lv_uuid=lvid,pv_uuid=pvid,offset=offset,sectors=sectors,fs_uuid=fsid,
                       protected_paths=["/",str(root)],daemon_roles=["fixture"])
            guard=StorageGuard(scope,digest(scope),lambda: {"fixture":process_identity(os.getpid())})
            assert guard()==guard()
            reject(lambda:StorageGuard(scope,"0"*64,lambda: {})())
            run("mount","-o","remount,ro",str(mount))
            reject(guard)
            run("mount","-o","remount,rw",str(mount))
            assert guard()==guard()
            print("PASS: Actual pinned combined storage and process view; wrong scope and RO mount rejected",flush=True)
            (mount/"fixture").write_bytes(b"disposable")
            print("PASS: Actual LVM VG/LV kernel UUID, single linear loop-backed fixture, ext4 mount; wrong LV and raw PV rejected",flush=True)
        finally:
            if mounted:
                run("umount",str(mount))
            if volume:
                lvm("lvremove","--yes",vg+"/"+lv)
            if group:
                lvm("vgremove","--yes",vg)
            if pv:
                lvm("pvremove","--yes",loop)
            assert run("losetup","--noheadings","--output","BACK-FILE",loop)==str(image)
            run("losetup","--detach",loop)
            print("PASS: Disposable LVM fixture removed",flush=True)


if __name__=="__main__":
    main()
