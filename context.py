import json
import os
import chromadb
import ast
import threading
import tempfile
import subprocess
from pathlib import Path
from watchdog.observers import Observer
from watchdog.events import FileSystemEventHandler
from memory import OllamaEmbeddings, CHROMA_DIR
from task_tools import resolve_path

BASE_DIR            = Path(__file__).parent
GOALS_FILE          = BASE_DIR / "goals.json"
PROJECTS_FILE       = BASE_DIR / "projects.json"   # Legacy fallback
INDEX_CACHE_FILE    = CHROMA_DIR.parent / "project_index_v3.json"
CHUNK_SIZE          = 20   
TOP_K_CHUNKS        = 4    
MAX_EXCERPT_CHARS   = 3000
INDEXED_EXTENSIONS  = {".py", ".md", ".txt", ".json", ".yaml", ".yml", ".csv", ".html", ".css", ".js"}
DISTANCE_THRESHOLD  = 400.0

_project_col = None

def _get_project_col():
    global _project_col
    if _project_col is None:
        client = chromadb.PersistentClient(path=str(CHROMA_DIR))
        _project_col = client.get_or_create_collection(
            name="projects_context_v2",
            embedding_function=OllamaEmbeddings(),
        )
    return _project_col


# ==========================================
# GOALS SYSTEM
# ==========================================

def load_goals() -> dict:
    """Load goals.json. Falls back to projects.json for backwards compatibility."""
    if GOALS_FILE.exists():
        return json.loads(GOALS_FILE.read_text(encoding="utf-8"))
    # Legacy fallback: convert old projects.json format to goals format
    if PROJECTS_FILE.exists():
        old = json.loads(PROJECTS_FILE.read_text(encoding="utf-8"))
        goals = {}
        for keyword, paths in old.items():
            goal_id = keyword.replace(" ", "_")
            goals[goal_id] = {
                "keywords": [keyword],
                "folders": list(paths.values()),
                "profile": ""
            }
        return goals
    return {}


def detect_goals(user_input: str, goals: dict) -> list[str]:
    """
    Scan user input for goal keywords. Returns a list of matching goal IDs.
    Matches longest keywords first to avoid partial matches 
    (e.g. "exam ide" should match before "exam").
    """
    input_lower = user_input.lower()
    matched = []

    # Build a flat list of (keyword, goal_id) sorted by keyword length descending
    keyword_map = []
    for goal_id, goal_data in goals.items():
        for kw in goal_data.get("keywords", []):
            keyword_map.append((kw.lower(), goal_id))
    keyword_map.sort(key=lambda x: len(x[0]), reverse=True)

    for kw, goal_id in keyword_map:
        if kw in input_lower and goal_id not in matched:
            matched.append(goal_id)

    return matched


def get_goal_profile(goal_id: str, goals: dict) -> str:
    """Read the profile.md for a given goal. Returns empty string if not found."""
    goal_data = goals.get(goal_id, {})
    profile_path = goal_data.get("profile", "")
    if not profile_path:
        return ""
    
    full_path = (BASE_DIR / profile_path).resolve()
    if full_path.is_relative_to(BASE_DIR / "knowledge") and full_path.is_file():
        return full_path.read_text(encoding="utf-8").strip()
    return ""


def get_goal_folders(goal_id: str, goals: dict) -> list[str]:
    """Get the folder paths for a given goal."""
    return goals.get(goal_id, {}).get("folders", [])


# ==========================================
# LEGACY COMPAT (kept for imports that still use these)
# ==========================================

def load_projects() -> dict:
    """Legacy wrapper. Returns old-style {keyword: {label: path}} dict from goals."""
    goals = load_goals()
    projects = {}
    for goal_id, goal_data in goals.items():
        keywords = goal_data.get("keywords", [goal_id])
        folders = goal_data.get("folders", [])
        if keywords and folders:
            projects[keywords[0]] = {"pc": folders[0]}
    return projects


def detect_project(user_input: str, projects: dict) -> str | None:
    """Legacy wrapper kept for backwards compatibility."""
    for keyword in projects:
        if keyword.lower() in user_input.lower():
            return keyword
    return None


# ==========================================
# INDEXING & SEMANTIC SEARCH (OPTIMIZED WITH BACKGROUND WATCHER, AST CHUNKING, & HYBRID SEARCH)
# ==========================================

def chunk_by_lines(filepath: Path) -> list[tuple[str, int, int]]:
    """
    Fallback line-based chunking.
    """
    try:
        lines = filepath.read_text(encoding="utf-8", errors="ignore").splitlines()
    except Exception:
        return []
    
    chunks = []
    for i in range(0, len(lines), CHUNK_SIZE):
        block = "\n".join(lines[i : i + CHUNK_SIZE]).strip()
        if block:
            chunks.append((block, i + 1, i + min(CHUNK_SIZE, len(lines) - i)))
    return chunks


def split_if_too_large(chunk_text: str, start_line: int, max_lines: int = CHUNK_SIZE * 2) -> list[tuple[str, int, int]]:
    lines = chunk_text.splitlines()
    if len(lines) <= max_lines:
        return [(chunk_text, start_line, start_line + len(lines) - 1)]
        
    sub_chunks = []
    for i in range(0, len(lines), CHUNK_SIZE):
        block = "\n".join(lines[i : i + CHUNK_SIZE]).strip()
        if block:
            sub_chunks.append((block, start_line + i, start_line + i + min(CHUNK_SIZE, len(lines) - i) - 1))
    return sub_chunks


def chunk_python_file(filepath: Path) -> list[tuple[str, int, int]]:
    """
    Chunk python files using AST to identify logical blocks (functions/classes).
    """
    try:
        source = filepath.read_text(encoding="utf-8", errors="ignore")
        tree = ast.parse(source)
    except Exception:
        return chunk_by_lines(filepath)

    lines = source.splitlines()
    chunks = []
    
    # Gather top-level classes and functions
    nodes = []
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            nodes.append(node)
            
    nodes.sort(key=lambda x: x.lineno)
    
    last_end = 0
    for node in nodes:
        start = node.lineno - 1
        end = getattr(node, "end_lineno", None)
        if end is None:
            end = len(lines)
            
        # If there's module-level code before this class/function, chunk it
        if start > last_end:
            module_chunk = "\n".join(lines[last_end:start]).strip()
            if module_chunk:
                chunks.extend(split_if_too_large(module_chunk, last_end + 1))
        
        node_chunk = "\n".join(lines[start:end]).strip()
        if node_chunk:
            chunks.extend(split_if_too_large(node_chunk, start + 1))
        last_end = end
        
    # Catch trailing module-level code
    if last_end < len(lines):
        module_chunk = "\n".join(lines[last_end:]).strip()
        if module_chunk:
            chunks.extend(split_if_too_large(module_chunk, last_end + 1))
                    
    if not chunks:
        return chunk_by_lines(filepath)
        
    return chunks


def chunk_non_python_file(filepath: Path) -> list[tuple[str, int, int]]:
    """
    Chunk non-python files (JS, CSS, HTML, MD, etc.) by grouping paragraph/blocks split by double newlines.
    """
    try:
        source = filepath.read_text(encoding="utf-8", errors="ignore")
    except Exception:
        return []
        
    lines = source.splitlines()
    chunks = []
    current_chunk = []
    start_line = 1
    
    for idx, line in enumerate(lines, start=1):
        current_chunk.append(line)
        if (not line.strip() and len(current_chunk) >= CHUNK_SIZE) or len(current_chunk) >= CHUNK_SIZE * 2:
            chunk_text = "\n".join(current_chunk).strip()
            if chunk_text:
                chunks.extend(split_if_too_large(chunk_text, start_line))
            current_chunk = []
            start_line = idx + 1
            
    if current_chunk:
        chunk_text = "\n".join(current_chunk).strip()
        if chunk_text:
            chunks.extend(split_if_too_large(chunk_text, start_line))
            
    return chunks


def index_single_file(filepath: Path, folder: str, goal_id: str):
    try:
        root = Path(folder).resolve()
        relative = filepath.relative_to(root)
        col = _get_project_col()
        str_path = str(filepath.resolve())
        if not filepath.exists() or not filepath.is_file():
            return
            
        # Avoid massive files (>5MB)
        if filepath.stat().st_size > 5 * 1024 * 1024:
            return
            
        if filepath.suffix == ".py":
            chunks = chunk_python_file(filepath)
        else:
            chunks = chunk_non_python_file(filepath)
            
        docs = []
        metadatas = []
        ids = []
        
        for idx, (chunk_text, start_line, end_line) in enumerate(chunks):
            label = f"# [{relative.as_posix()} lines {start_line}-{end_line}]"
            docs.append(f"{label}\n{chunk_text}")
            meta = {"file": str_path, "folder": str(Path(folder).resolve())}
            if goal_id:
                meta["goal"] = goal_id
            metadatas.append(meta)
            ids.append(f"{root}:{str_path}:{idx}")
            
        where = {"$and": [{"file": str_path}, {"folder": str(root)}]}
        previous = set(col.get(where=where, include=[])["ids"])
        if docs:
            col.upsert(documents=docs, metadatas=metadatas, ids=ids)
        stale = previous.difference(ids)
        if stale:
            col.delete(ids=list(stale))
            
        return True
    except Exception:
        print(f"[Watcher] Could not index {filepath.name}. Check the local embedding model.")
        return False


def indexable(root, path, check_ignore=True):
    try:
        relative = path.relative_to(root)
        if resolve_path(root, str(relative)) != path:
            return False
        if path.suffix.lower() not in INDEXED_EXTENSIONS or not path.is_file():
            return False
        if path.stat().st_size > 5 * 1024 * 1024:
            return False
        return not check_ignore or relative.as_posix() not in ignored_paths(root, [relative.as_posix()])
    except (OSError, ValueError):
        return False


def ignored_paths(root, paths):
    if not paths:
        return set()
    git = subprocess.run(
        ["git", "-C", str(root), "check-ignore", "-z", "--stdin"],
        input=("\0".join(paths) + "\0").encode("utf-8"), stdout=subprocess.PIPE,
        stderr=subprocess.PIPE, timeout=15, check=False,
    )
    if git.returncode == 128 and b"not a git repository" in git.stderr:
        return set()
    if git.returncode not in (0, 1):
        raise ValueError("Git could not check project ignore rules.")
    return set(git.stdout.decode("utf-8").split("\0"))


def iter_project_files(root):
    for folder, dirs, files in os.walk(root):
        parent = Path(folder)
        accepted = []
        for name in dirs:
            directory = parent / name
            try:
                if resolve_path(root, str(directory.relative_to(root))) == directory:
                    accepted.append(name)
            except (ValueError, OSError):
                continue
        dirs[:] = accepted
        for name in files:
            yield parent / name


def configured_folders():
    folders = {}
    for goal, settings in load_goals().items():
        for folder in settings.get("folders", []):
            path = Path(folder).expanduser().resolve()
            if path.is_dir():
                folders[str(path)] = goal
    return folders


def sync_all_goals(folders=None):
    folders = configured_folders() if folders is None else folders
    try:
        cache = json.loads(INDEX_CACHE_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        cache = {}
    current = {}
    found = set()
    col = _get_project_col()
    for folder, goal in folders.items():
        root = Path(folder)
        files = {file.relative_to(root).as_posix(): file for file in iter_project_files(root)
                 if indexable(root, file, check_ignore=False)}
        ignored = ignored_paths(root, list(files))
        for relative, file in files.items():
            if relative in ignored:
                continue
            try:
                stat = file.stat()
            except FileNotFoundError:
                continue
            key = json.dumps([folder, str(file)])
            revision = [stat.st_mtime_ns, stat.st_size, goal]
            found.add((folder, str(file)))
            if cache.get(key) == revision or index_single_file(file, folder, goal):
                current[key] = revision

    indexed = col.get(include=["metadatas"])
    stale = [identifier for identifier, metadata in zip(indexed["ids"], indexed["metadatas"])
             if (metadata["folder"], metadata["file"]) not in found]
    if stale:
        col.delete(ids=stale)

    INDEX_CACHE_FILE.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=INDEX_CACHE_FILE.parent,
                                     delete=False) as temporary:
        json.dump(current, temporary)
    try:
        os.replace(temporary.name, INDEX_CACHE_FILE)
    finally:
        Path(temporary.name).unlink(missing_ok=True)
    return len(current) == len(found)


class ProjectFileHandler(FileSystemEventHandler):
    def __init__(self, root, changed):
        super().__init__()
        self.root = root
        self.changed = changed

    def on_any_event(self, event):
        if event.event_type not in {"created", "modified", "deleted", "moved"}:
            return
        if event.is_directory and event.event_type == "modified":
            return
        for value in (event.src_path, event.dest_path):
            if not value:
                continue
            path = Path(value)
            try:
                relative = path.relative_to(self.root)
                if resolve_path(self.root, str(relative)) != path:
                    continue
            except (OSError, ValueError):
                continue
            if event.is_directory or path.name == ".gitignore" or path.suffix.lower() in INDEXED_EXTENSIONS:
                self.changed.set()
                return


def _watcher_loop():
    changed = threading.Event()
    observer = Observer()
    observer.start()
    previous = None
    retry = True
    try:
        while True:
            try:
                folders = configured_folders()
                if folders != previous:
                    observer.unschedule_all()
                    for folder in folders:
                        observer.schedule(ProjectFileHandler(Path(folder), changed), folder, recursive=True)
                    previous = folders
                    retry = True
                if changed.is_set() or retry:
                    changed.clear()
                    retry = not sync_all_goals(folders)
            except Exception as exc:
                print(f"[Watcher] Project sync will retry ({type(exc).__name__}).")
                retry = True
            # Coalesce consecutive writes and reread project settings even without file events.
            threading.Event().wait(5 if not retry else 15)
    finally:
        observer.stop()
        observer.join()


def start_background_watcher():
    thread = threading.Thread(target=_watcher_loop, daemon=True)
    thread.start()


def lexical_score(document: str, query: str) -> float:
    """
    Calculates a simple lexical score (0.0 to 1.0+) based on keyword matching.
    """
    query_words = [w.lower() for w in query.split() if len(w) > 2]
    if not query_words:
        return 0.0
        
    doc_lower = document.lower()
    score = 0.0
    
    # Exact phrase match bonus
    if query.lower() in doc_lower:
        score += 2.0
        
    # Individual keyword match
    matched_words = 0
    for word in query_words:
        if word in doc_lower:
            matched_words += 1
            freq = doc_lower.count(word)
            score += 0.5 * min(freq, 5) # Cap frequency to prevent spamming
            
    coverage = matched_words / len(query_words)
    score += coverage * 1.5
    
    return score


def query_hybrid_search(folders: list, query: str, goal_id: str = "", top_k: int = TOP_K_CHUNKS) -> str:
    col = _get_project_col()
    folder_strings = [str(Path(f).resolve()) for f in folders]
    
    try:
        total_chunks = col.count()
        if total_chunks == 0:
            return ""
            
        n_candidates = min(25, total_chunks)
        results = col.query(
            query_texts=[query],
            n_results=n_candidates,
            where={"folder": {"$in": folder_strings}}
        )
    except Exception as e:
        print(f"  [!] Hybrid search query error: {e}")
        return ""
        
    if not results.get("documents") or not results["documents"][0]:
        return ""
        
    documents = results["documents"][0]
    distances = results.get("distances", [[]])[0]
    metadatas = results.get("metadatas", [[]])[0]
    
    scored_candidates = []
    
    for idx, doc in enumerate(documents):
        if idx >= len(metadatas):
            continue
        metadata = metadatas[idx]
        file = Path(metadata["file"])
        if not file.is_file() or not indexable(Path(metadata["folder"]), file):
            continue
        distance = distances[idx] if idx < len(distances) else DISTANCE_THRESHOLD
        
        # Calculate semantic similarity
        semantic_sim = max(0.0, 1.0 - (distance / DISTANCE_THRESHOLD))
        
        # Calculate lexical score
        lex_score = lexical_score(doc, query)
        
        # Hybrid combined score
        combined_score = (1.0 * semantic_sim) + (0.8 * lex_score)
        
        if distance < DISTANCE_THRESHOLD or lex_score > 0.1:
            scored_candidates.append({
                "doc": doc,
                "score": combined_score
            })
            
    scored_candidates.sort(key=lambda x: x["score"], reverse=True)

    excerpts = []
    seen = set()
    remaining = MAX_EXCERPT_CHARS
    for candidate in scored_candidates:
        if len(excerpts) >= top_k:
            break
        document = candidate["doc"]
        # The first line identifies the file and line range. Compare the code itself.
        body = document.partition("\n")[2].strip()
        cost = len(document) + (2 if excerpts else 0)
        if not body or body in seen or cost > remaining:
            continue
        excerpts.append(document)
        seen.add(body)
        remaining -= cost

    return "\n\n".join(excerpts)


def get_relevant_chunks(folders: list, query: str, goal_id: str = "", top_k: int = TOP_K_CHUNKS) -> str:
    return query_hybrid_search(folders, query, goal_id, top_k)
