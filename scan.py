"""Offline release gate for static source exports. All diagnostics omit content.
Inventory mode triages the development tree and never approves it for publication.
Git objects require separate review. Never point this at an untrusted live mount.
"""
import argparse
from collections import Counter
import gzip
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import re
import stat
from zipfile import ZipFile

LIMIT, TOTAL = 32 << 20, 256 << 20
MEMBERS, DEPTH = 12000, 4
# Reviewed screenshots contain only IHDR, IDAT and IEND chunks. Check both
# path and bytes independently of SHA256SUMS. New pixels need a fresh review.
REVIEWED_SCREENSHOTS = {
    "docs/assets/workbench.png": "36b7a2af4ef3c5ea293c0dde43a5d27997a55cc21f25561ec26bb4324e5b0b6d",
    "docs/assets/clarify.png": "f9de8a4eeaaa9921b1254ddd06d057bb80805445426d352757732041796b2a8e",
    "docs/assets/recovery.png": "bfa323e10f16b6e36ffdd005e431435d9e1477bc901b09da6b514465389d40ef",
}
CACHE = {".data", "__pycache__", ".venv", ".pytest_cache", ".mypy_cache", "node_modules"}
BIN = {".exe", ".whl", ".dll", ".pyc", ".gguf", ".pt", ".safetensors", ".so", ".o",
       ".pyd", ".a", ".db", ".sqlite", ".sqlite3", ".dmp", ".test", ".log"}
HIDDEN = {".ssh", ".aws", ".kube", ".docker", ".gcloud", ".gnupg", ".azure", ".codex"}
SENSITIVE = re.compile(
    r"(?i)^(?:\.env(?:\..*)?|\.netrc|_netrc|\.npmrc|\.pypirc|\.git-credentials|"
    r"credentials?(?:\..*)?|auth\.json|(?:service[_-]?account|client[_-]?secret).*\.json|"
    r".*kubeconfig.*|id_(?:rsa|ecdsa|dsa|ed25519)(?:\.pub)?|.*\.(?:p12|pfx|pem|key|jks|kdbx|keystore))$")
PERSONAL = re.compile(r"(?i)(?:简历|面试|求职|自我介绍|(?:^|[-_. ])(?:resume|cv|interview|cover.?letter)(?:$|[-_. ]))")
COUPLING = re.compile(r"(?i)(?:reel[g]uard|rg[-_](?:smoke|rabbitmq|keda)|/root/r[g](?:/|\b))")
RULES = {
    "local_path": re.compile(r"(?i)(?<![a-z0-9_?\\])(?:[a-z]:[\\/]+|/mnt/[a-z]/|/User[s]/|/hom[e]/[^/$\s]+/|"
                             r"\\\\(?:wsl\$|wsl\.localhost)\\)"),
    "external_project": COUPLING,
    "private_key": re.compile(r"-----BEGIN (?:[A-Z0-9-]+ )*PRIVATE KEY-----|-----BEGIN PGP PRIVATE KEY BLOC[K]-----"),
    "access_token": re.compile(
        r"(?:gh[pousr]_[a-zA-Z0-9]{30,}|github_pat_[A-Za-z0-9_]{40,}|glpat-[\w-]{20,}|"
        r"sk-(?:proj-|ant-)?[a-zA-Z0-9_-]{24,}|(?:AKIA|ASIA)[A-Z0-9]{16}|AIza[\w-]{35}|"
        r"xox[baprs]-[a-zA-Z0-9-]{14,}|eyJ[\w-]{10,}\.[\w-]{8,}\.[\w-]{8,}|"
        r"(?i:\bBearer[ \t]+[a-z0-9+/._~=-]{12,}|\bBasic[ \t]+[a-z0-9+/]{10,}={0,2}(?![a-z0-9/.])))"),
    "embedded_password": re.compile(r"(?i)://[^\s:/@'\"<>]{0,100}:[^\s/:@'\"{%$<>]{1,256}@"),
    "personal_material": re.compile(r"(?:个人[简]历|面试[话]术|简历[措]辞|求职[材]料|面试[问]答|面试[题]库)"),
}
ASSIGNMENT = re.compile(
    r"""(?ix)(?<![\w-])['"]?(?:[a-z0-9]+[_-])*(?:password|passwd|pwd|api[_-]?key|api[_-]?token|
        auth[_-]?token|access[_-]?token|refresh[_-]?token|private[_-]?key|secret(?:[_-]?key)?|token)
        ['"]?[ \t]*(?::|=(?!=))[ \t]*(?:['"]([^'"\r\n]{1,512})['"]|([a-z0-9_+=.-]{1,512})(?=[ \t\r\n,\#]|$))""")
PLACEHOLDERS = {"", "-", "none", "null", "true", "false", "dummy", "unused", "not-needed",
                "local", "local-only", "not-required", "not-used", "redacted", "placeholder", "example"}


def hits(text, suffix):
    """First offset per category only."""
    for kind, rule in RULES.items():
        m = rule.search(text)
        if m:
            yield kind, text.count("\n", 0, m.start()) + 1
    for m in ASSIGNMENT.finditer(text):
        quoted, plain = m.groups()
        if m[0].upper().startswith("PASSWORD " + ":'") and suffix in {".sql",".yaml",".yml"}:
            if " LOGIN " in text[max(m.start()-12,0):m.start()].upper():
                continue  # psql variable bound via CREATE ROLE
        if not quoted and suffix in {".py",".go",".js",".ts",".html",".ps1",".mod"}:
            continue
        value = (quoted or plain).strip()
        if value.lower() in PLACEHOLDERS or value.startswith(("$", "{", "<", "%(", "%s")):
            continue
        yield "credential_literal", text.count("\n", 0, m.start()) + 1
        break


def label(name):
    # Sanitize untrusted member names, which may themselves contain sensitive data.
    if (len(name)>200 or any(ord(x)<32 for x in name) or name in {".",".."} or
            any(x in name for x in ":\\/") or RULES["access_token"].search(name)):
        return "entry-" + sha256(name.encode("utf8","surrogatepass")).hexdigest()[:12]
    return name


def linked(meta):
    return stat.S_ISLNK(meta.st_mode) or bool(getattr(meta, "st_file_attributes", 0) & 0x400)


class _Scan:
    def __init__(self, inventory):
        self.inventory = inventory
        self.counts = Counter()
        self.findings = []
        self.excluded = []
        self.history = "no_git_metadata_history_not_audited"
        self.budget = TOTAL
        self.pinned = set()

    def block(self, path, kind, line=0):
        self.findings.append(dict(path=path, kind=kind, line=line))

    def check_name(self, path, name):
        low = name.lower()
        if low in {".git", ".gitmodules"}:
            self.history = "git_metadata_present_separate_history_review_required"
            self.block(path, "git_history_unscanned")
            return False
        if low in CACHE | HIDDEN:
            self.block(path, "private_directory")
            return False
        if SENSITIVE.fullmatch(low) and low not in {".env.example",".env.template"}:
            self.block(path, "sensitive_file")
        if PERSONAL.search(name):
            self.block(path, "career_material")
        if COUPLING.search(name):
            self.block(path, "external_project")
        if RULES["access_token"].search(name):
            self.block(path, "sensitive_filename")
        if Path(low).suffix in BIN and not SENSITIVE.fullmatch(low):
            self.block(path, "runtime_artifact")
            return False
        return True

    def directory(self, folder, prefix=""):
        try:
            children=sorted(folder.iterdir(),key=lambda p:p.name)
        except OSError:
            self.block(prefix or ".", "unreadable_directory")
            return
        for p in children:
            if self.budget<0:
                return
            name=p.name
            path=prefix+label(name)
            try:
                meta=p.lstat()
                if linked(meta):
                    self.block(path,"link_or_junction")
                    continue
                if self.inventory and (name.lower() in CACHE or
                                      (p.suffix.lower() in BIN and not SENSITIVE.fullmatch(name))):
                    self.excluded.append(path)
                    continue
                if self.inventory and path.startswith("reports/") and path not in self.pinned:
                    if not any(key.startswith(path+"/") for key in self.pinned):
                        self.excluded.append(path)
                        continue
                if not self.check_name(path,name):
                    continue
                if stat.S_ISDIR(meta.st_mode):
                    self.directory(p,path+"/")
                elif not stat.S_ISREG(meta.st_mode):
                    self.block(path,"special_file")
                elif meta.st_size>LIMIT:
                    self.block(path,"file_too_large")
                else:
                    with p.open("rb") as f:
                        data=f.read(LIMIT+1)
                    if len(data)!=meta.st_size:
                        self.block(path,"file_changed")
                        continue
                    self.counts["files"]+=1
                    self.inspect(data,path,0)
            except (OSError,ValueError):
                self.block(path,"unreadable")

    def inspect(self,data,path,depth):
        if len(data)>LIMIT:
            self.block(path,"entry_too_large")
            return
        self.budget-=len(data)
        if self.budget<0:
            self.block(path,"total_budget_exceeded")
            return
        suffix=Path(path).suffix.lower()
        if depth == 0 and path in REVIEWED_SCREENSHOTS:
            if sha256(data).hexdigest() != REVIEWED_SCREENSHOTS[path]:
                self.block(path, "screenshot_review_required")
            else:
                self.counts["reviewed_screenshots"] += 1
            return
        is_zip=data.startswith((b"PK\x03\x04",b"PK\x05\x06")) or suffix==".zip"
        is_gz=data.startswith(b"\x1f\x8b") or suffix in {".gz",".gzip"}
        if is_zip or is_gz:
            if depth>=DEPTH:
                self.block(path,"archive_depth")
                return
            self.counts["archives"]+=1
            try:
                if is_zip:
                    self.zip(data,path,depth)
                elif data.startswith(b"\x1f\x8b"):
                    with gzip.GzipFile(fileobj=BytesIO(data)) as f:
                        self.inspect(f.read(min(self.budget,LIMIT)+1),path+"!payload",depth+1)
                else:
                    self.block(path,"invalid_gzip")
            except Exception:
                self.block(path,"unreadable_archive")
            return
        self.text(data,path,suffix)

    def text(self,data,path,suffix):
        try:
            if b"\x00" in data:
                raise ValueError
            text=data.decode("utf-8-sig")
        except ValueError:
            self.block(path,"uninspected_binary")
            return
        self.counts["text_objects"]+=1
        for kind,line in hits(text,suffix):
            self.block(path,kind,line)

    def zip(self,data,path,depth):
        if not data.startswith((b"PK\x03\x04",b"PK\x05\x06")):
            self.block(path,"invalid_zip")
            return
        with ZipFile(BytesIO(data)) as z:
            if z.comment:
                self.text(z.comment,path+"!comment","")
            seen=set()
            for i,entry in enumerate(z.infolist()):
                self.counts["members"]+=1
                if self.counts["members"]>MEMBERS:
                    self.block(path,"member_budget_exceeded")
                    return
                raw=entry.orig_filename
                parts=raw.removesuffix("/").split("/")
                if (entry.filename!=raw or any(x in raw for x in (":","\\")) or
                        any(s in ("",".","..") or s.endswith((" ",".")) for s in parts)):
                    self.block(path+"!#"+str(i),"unsafe_member_name")
                    continue
                key="/".join(parts).casefold()
                member=path+"!"+"/".join(map(label,parts))
                if key in seen:
                    self.block(member,"duplicate_member")
                    continue
                seen.add(key)
                if entry.comment:
                    self.text(entry.comment,member+"!comment","")
                if not all(self.check_name(member,s) for s in parts
                           if not (self.inventory and s==".data")):
                    continue
                mode=stat.S_IFMT(entry.external_attr>>16)
                if mode not in {0,stat.S_IFREG,stat.S_IFDIR}:
                    self.block(member,"archive_link_or_device")
                elif entry.flag_bits & 1:
                    self.block(member,"encrypted_member")
                elif entry.is_dir():
                    if entry.file_size:
                        self.block(member,"directory_has_data")
                elif entry.file_size>LIMIT:
                    self.block(member,"entry_too_large")
                else:
                    with z.open(entry) as f:
                        self.inspect(f.read(min(self.budget,LIMIT)+1),member,depth+1)
                    if self.budget<0:
                        return


def inspect_tree(root: Path, *, inventory=False) -> dict:
    """Return only relative names, offsets, categories and audit coverage."""
    root=Path(root)
    scan=_Scan(inventory)
    try:
        meta=root.lstat()
        if linked(meta) or not stat.S_ISDIR(meta.st_mode):
            scan.block(".","unsafe_root")
        else:
            if inventory:
                deploy=root/"deploy"
                pins=deploy/"runtime.sha256"
                if (deploy.is_dir() and not linked(deploy.lstat()) and pins.is_file()
                        and not linked(pins.lstat()) and pins.stat().st_size<LIMIT):
                    for row in pins.read_text("ascii").splitlines():
                        member=row.partition("  ")[2]
                        if member.startswith("reports/"):
                            scan.pinned.add(member)
            scan.directory(root)
    except (OSError,ValueError,RecursionError):
        scan.block(".","incomplete_traversal")
    if not scan.counts["files"]:
        scan.block(".","empty_tree")
    return dict(version=1,mode="source_inventory" if inventory else "strict_export",
                passed=not scan.findings and not inventory,history=scan.history,
                counts=dict(scan.counts), inspected_bytes=TOTAL-scan.budget,
                by_kind=dict(Counter(f["kind"] for f in scan.findings)),
                findings=scan.findings,excluded=scan.excluded)


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root",type=Path)
    parser.add_argument("--inventory",action="store_true")
    parser.add_argument("--out",type=Path)
    args=parser.parse_args()
    result=inspect_tree(args.root,inventory=args.inventory)
    if args.out:
        args.out.parent.mkdir(parents=True,exist_ok=True)
        with args.out.open("x",encoding="utf8") as f:
            json.dump(result,f,indent=2,ensure_ascii=True)
    print(json.dumps({k:v for k,v in result.items() if k not in {"findings","excluded"}} if args.out else result))
    if not args.inventory and not result["passed"]:
        raise SystemExit(1)
