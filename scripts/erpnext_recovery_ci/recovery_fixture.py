"""GitHub-hosted synthetic native Frappe recovery, no production data."""
import json
import os
from pathlib import Path
import sys
import tarfile
import frappe
from frappe.utils.password import set_encrypted_password,get_decrypted_password

SOURCE="ci-ccpc-recovery-source.localhost"
TARGET="ci-ccpc-recovery-target.localhost"
ITEM="CI-CCPC-RECOVERY-001"
GROUP="CI Recovery Items"
SECRET="synthetic-recovery-proof-not-a-credential"
FILES={False:("ccpc-recovery-public.txt",b"synthetic public recovery\n"),
       True:("ccpc-recovery-private.txt",b"synthetic private recovery\n")}

def guard(site):
    assert os.environ.get("GITHUB_ACTIONS")=="true"
    assert os.environ.get("RUNNER_ENVIRONMENT")=="github-hosted"
    assert os.environ.get("GITHUB_REPOSITORY")=="ccpcerp/ccpc-frappe-deployment"
    assert site in (SOURCE,TARGET)
    assert Path.cwd()==Path(os.environ["BENCH_DIR"]).resolve()/"sites"
    p=Path(site)
    assert p.is_dir() and not p.is_symlink()
    cfg=json.loads((p/"site_config.json").read_text())
    name="ci_ccpc_recovery_"+("source" if site==SOURCE else "target")
    port=3306 if site==SOURCE else 3307
    assert cfg.get("db_name")==name and cfg.get("db_host")=="127.0.0.1"
    assert int(cfg.get("db_port",3306))==port and cfg.get("db_type")=="mariadb"
    frappe.init(site=site,sites_path=".")
    frappe.connect()
    assert frappe.db.sql("SELECT DATABASE()")[0][0]==name
    frappe.set_user("Administrator")
    assert set(frappe.get_installed_apps())=={"frappe","erpnext","ccpcerp"}
    assert frappe.db.exists("DocType","Withdrawal Slip")
    return p

def seed():
    guard(SOURCE)
    assert not frappe.db.exists("Item",ITEM)
    assert not frappe.get_system_settings("encrypt_backup"),"Expected unencrypted synthetic native fixture"
    # Fresh app installation does not run the ERPNext setup wizard.
    root="All Item Groups"
    assert not frappe.db.exists("Item Group",GROUP)
    if not frappe.db.exists("Item Group",root):
        assert not frappe.db.count("Item Group")
        frappe.get_doc(dict(doctype="Item Group",item_group_name=root,is_group=1)).insert()
    assert frappe.db.get_value("Item Group",root,"is_group")==1
    frappe.get_doc(dict(doctype="Item Group",item_group_name=GROUP,
                        parent_item_group=root,is_group=0)).insert()
    if not frappe.db.exists("UOM","Nos"):
        frappe.get_doc(dict(doctype="UOM",uom_name="Nos",enabled=1,must_be_whole_number=1)).insert()
    assert frappe.db.get_value("UOM","Nos","enabled")==1
    doc=frappe.get_doc(dict(doctype="Item",item_code=ITEM,item_name=ITEM,
                            item_group=GROUP,stock_uom="Nos",is_stock_item=1))
    doc.insert()
    for private,(name,contents) in FILES.items():
        # Insert content once through the File controller; the legacy helper
        # prewrites the blob before File.before_insert can allocate its name.
        dest=Path(SOURCE)/("private" if private else "public")/"files"/name
        assert not dest.exists() and not dest.is_symlink()
        assert not frappe.db.exists("File",{"file_name":name})
        f=frappe.get_doc(dict(doctype="File",file_name=name,content=contents,
                              attached_to_doctype="Item",attached_to_name=doc.name,
                              is_private=int(private))).insert()
        expected=("/private/files/" if private else "/files/")+name
        assert f.file_name==name and f.file_url==expected and int(f.is_private)==int(private), "Unexpected synthetic attachment identity"
        assert dest.read_bytes()==contents
        print("PASS: validated "+("private" if private else "public")+" attachment written once",flush=True)
    set_encrypted_password("User","Administrator",SECRET,"api_secret")
    frappe.db.commit()
    print("PASS: synthetic ERPNext Item, linked File records and encrypted Frappe field",flush=True)

def check(site):
    p=guard(site)
    item=frappe.get_doc("Item",ITEM)
    assert item.item_name==ITEM and item.stock_uom=="Nos" and int(item.is_stock_item)==1
    assert item.item_group==GROUP
    group=frappe.get_doc("Item Group",GROUP)
    assert group.parent_item_group=="All Item Groups" and not group.is_group
    assert frappe.db.get_value("UOM","Nos","enabled")==1
    linked=frappe.get_all("File",filters={"attached_to_doctype":"Item","attached_to_name":ITEM},
                         fields=["file_name","file_url","is_private"])
    assert len(linked)==2
    for private,(name,contents) in FILES.items():
        url=("/private/files/" if private else "/files/")+name
        assert sum(x.file_name==name and x.file_url==url and int(x.is_private)==int(private)
                   for x in linked)==1
        assert (p/("private" if private else "public")/"files"/name).read_bytes()==contents
    assert get_decrypted_password("User","Administrator","api_secret")==SECRET
    print("PASS: "+("restored" if site==TARGET else "original")+
          " ERPNext Item, CCPC schema, both File links and bytes, decrypted synthetic field",flush=True)

def transfer():
    p=guard(TARGET)
    backup=Path(os.environ["RECOVERY_BACKUP"])
    original=json.loads((backup/"config.json").read_text())
    assert original==json.loads((Path(SOURCE)/"site_config.json").read_text())
    target=json.loads((p/"site_config.json").read_text())
    from cryptography.fernet import Fernet
    key=original["encryption_key"]
    Fernet(key.encode())
    assert target["db_name"]!=original["db_name"] and int(target.get("db_port",3306))!=int(original.get("db_port",3306))
    for private,(name,contents) in FILES.items():
        archive=backup/("private.tar" if private else "public.tar")
        with tarfile.open(archive,"r:") as tf:
            matches=[]
            for m in tf:
                parts=Path(m.name).parts
                assert not m.name.startswith("/") and ".." not in parts and not m.issparse()
                assert m.isdir() or m.isfile()
                if m.isfile() and m.name.rsplit("/",1)[-1]==name:
                    matches.append(m)
            assert len(matches)==1 and matches[0].size==len(contents)
            with tf.extractfile(matches[0]) as stream:
                data=stream.read(len(contents)+1)
            assert data==contents
        dest=p/("private" if private else "public")/"files"/name
        with dest.open("xb") as out:
            out.write(data)
    # Only the original encryption key; no source database config copied.
    target["encryption_key"]=key
    config=p/"site_config.json"
    stage=p/"site_config.recovery-fixture"
    with stage.open("x") as out:
        os.fchmod(out.fileno(),0o600)
        json.dump(target,out)
        out.flush();os.fsync(out.fileno())
    stage.replace(config)
    print("PASS: known attachment bytes and encryption key restored, separate DB configuration retained",flush=True)

if __name__=="__main__":
    try:
        mode=sys.argv[1:]
        if mode==["seed"]: seed()
        elif mode==["transfer"]: transfer()
        elif mode==["source"]: check(SOURCE)
        elif mode==["target"]: check(TARGET)
        else: raise SystemExit("Hosted fixture mode required")
    finally:
        frappe.destroy()
