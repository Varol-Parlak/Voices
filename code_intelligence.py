"""Read current, visible workspace files. Language analysis uses a disposable source snapshot."""
import ast
import json
import re
import subprocess
import sys
import tempfile
import threading
from pathlib import Path
from urllib.parse import unquote

from project_paths import ProjectPaths
from process_tools import scrub_environment
from scoped_memory import SECRET


def sources(root, checkpoint, suffixes, maximum=150):
    total = 0
    for path in ProjectPaths(root,checkpoint).walk(root):
        if path.suffix not in suffixes:
            continue
        try:
            if path.stat().st_size>180_000:
                continue
            text = path.read_text(encoding="utf8")
        except (OSError,UnicodeError):
            continue
        if SECRET.search(text):
            continue
        yield path.relative_to(root),text
        total += len(text)
        maximum -= 1
        if maximum<=0 or total>=2_000_000:
            break


def excerpts(root,query,checkpoint):
    terms = set(re.findall(r"[a-zA-Z_]\w{3,}",query.lower()))
    if not terms:
        return ""
    matches = []
    for path,text in sources(root,checkpoint,{".py",".js",".ts",".tsx",".css",".html",".md",".rs",".go"}):
        for line,content in enumerate(text.splitlines(),1):
            if not content.strip() or len(content)>500:
                continue
            score = len(terms.intersection(re.findall(r"\w+",content.lower())))
            if score:
                matches.append((score,f"{path.as_posix()}:{line} {content.strip()}"))
    return "\n".join(text for _,text in sorted(matches,reverse=True)[:10])[:3000]


def rpc(process, method, params, number=None):
    envelope = {"jsonrpc":"2.0","method":method,"params":params}
    if number is not None:
        envelope["id"]=number
    data = json.dumps(envelope).encode()
    process.stdin.write(f"Content-Length: {len(data)}\r\n\r\n".encode()+data)
    process.stdin.flush()
    if number is None:
        return
    while True:
        length = 0
        while True:
            line = process.stdout.readline(500)
            if not line:
                raise ValueError("Language server disconnected.")
            if not line.strip():
                break
            if line.lower().startswith(b"content-length:"):
                length = int(line.split(b":")[1])
        if not 0<length<=4_000_000:
            raise ValueError("Invalid language response.")
        packet = json.loads(process.stdout.read(length))
        if packet.get("id")==number:
            return packet.get("result") or []


def language_query(files, target, method, line, column):
    with tempfile.TemporaryDirectory() as temporary:
        folder = Path(temporary).resolve()
        for path,text in files.items():
            copy = folder/path
            copy.parent.mkdir(parents=True,exist_ok=True)
            copy.write_text(text,encoding="utf8")
        uri = (folder/target).as_uri()
        with subprocess.Popen([sys.executable,"-I","-m","pylsp"],stdin=subprocess.PIPE,stdout=subprocess.PIPE,
                  stderr=subprocess.DEVNULL,env=scrub_environment(),cwd=Path(sys.executable).parent) as process:
            timer = threading.Timer(10,process.kill)
            timer.start()
            try:
                rpc(process,"initialize",{"rootUri":folder.as_uri(),"capabilities":{},"processId":None},1)
                rpc(process,"initialized",{})
                rpc(process,"textDocument/didOpen",{"textDocument":{"uri":uri,"languageId":"python",
                    "version":1,"text":files[target]}})
                request = {"textDocument":{"uri":uri}}
                if method!="documentSymbol":
                    request["position"]={"line":line-1,"character":column-1}
                if method=="references":
                    request["context"]={"includeDeclaration":True}
                found = rpc(process,"textDocument/"+method,request,2)
                results = []
                for item in (found if isinstance(found,list) else [found])[:100]:
                    loc = item.get("location",item)
                    name = loc.get("uri",uri)
                    rel = next((p for p in files if unquote((folder/p).as_uri()).casefold()==unquote(name).casefold()),None)
                    if rel is not None:
                        results.append(dict(path=rel.as_posix(),line=loc["range"]["start"]["line"]+1,
                                            name=item.get("name","")))
                rpc(process,"shutdown",None,3)
                rpc(process,"exit",None)
                return results
            finally:
                timer.cancel()
                process.kill()


def navigate(root,args,checkpoint):
    path = ProjectPaths(root,checkpoint).resolve(args["path"])
    relative = path.relative_to(root)
    if not path.is_file() or path.stat().st_size>180_000:
        raise ValueError("Select a source file under 180 KB.")
    source = path.read_text(encoding="utf8")
    if SECRET.search(source):
        raise ValueError("File may contain credentials.")
    op,line,col = args["operation"],args["line"],args["column"]
    if op=="diagnostics" and path.suffix==".py":
        try:
            ast.parse(source)
            return {"engine":"Python syntax","diagnostics":[]}
        except SyntaxError as error:
            return {"engine":"Python syntax","diagnostics":[{"line":error.lineno,"message":error.msg}]}
    files = dict(sources(root,checkpoint,{path.suffix}))
    files[relative] = source
    if path.suffix==".py":
        try:
            hits = language_query(files,relative,op,line,col)
            if hits:
                return {"engine":"pylsp","locations":hits}
        except (OSError,ValueError,KeyError,subprocess.SubprocessError):
            pass
    lines = source.splitlines()
    token = next((m.group() for m in re.finditer(r"\w+",lines[line-1] if line<=len(lines) else "")
                  if m.start()<=col-1<m.end()),"")
    if op=="documentSymbol":
        token = "def|class|function|const|interface"
    if not token:
        return {"engine":"text","locations":[]}
    pattern = re.compile(r"\b(?:"+token+r")\b")
    return {"engine":"text","locations":[{"path":p.as_posix(),"line":n,"preview":s[:200]}
        for p,content in files.items() for n,s in enumerate(content.splitlines(),1) if pattern.search(s)][:100]}
