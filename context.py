import ast
import json
import os
import socket
import tempfile
import threading
from pathlib import Path

from watchdog.events import FileSystemEventHandler
from watchdog.observers import Observer

from memory import CHROMA_DIR, OllamaEmbeddings
from project_paths import ENV_TEMPLATES, ProjectPaths
from project_registry import configured_folders

INDEX_CACHE_FILE = CHROMA_DIR.parent / "project_index_v3.json"
CHUNK_FORMAT_VERSION = 3
CHUNK_SIZE = 20
TOP_K_CHUNKS = 4
MAX_EXCERPT_CHARS = 3000
INDEXED_EXTENSIONS = {".py", ".md", ".txt", ".json", ".yaml", ".yml", ".csv", ".html", ".css", ".js"}
DISTANCE_THRESHOLD = 400.0

_project_col = None
_project_col_lock = threading.Lock()


def ollama_online():
    try:
        with socket.create_connection(("127.0.0.1", 11434), timeout=0.2):
            return True
    except OSError:
        return False


def _get_project_col():
    global _project_col
    # The watcher and the first context-enabled task can start together.
    with _project_col_lock:
        if _project_col is None:
            if not ollama_online():
                raise ConnectionError("Local embeddings are offline.")
            import chromadb

            client = chromadb.PersistentClient(path=str(CHROMA_DIR))
            _project_col = client.get_or_create_collection(
                name="projects_context_v2",
                embedding_function=OllamaEmbeddings(),
            )
        return _project_col


def _line_chunks(lines, start, end, width):
    """Yield nonblank slices with inclusive, one-based source coordinates."""
    for offset in range(start, end, width):
        first, last = offset, min(offset + width, end)
        while first < last and not lines[first].strip():
            first += 1
        while first < last and not lines[last - 1].strip():
            last -= 1
        if first < last:
            yield "\n".join(lines[first:last]), first + 1, last


def chunk_python_file(filepath: Path):
    return python_chunks(filepath.read_text(encoding="utf-8", errors="ignore"))


def python_chunks(source):
    lines = source.splitlines()
    try:
        tree = ast.parse(source)
    except (SyntaxError, ValueError, RecursionError):
        return list(_line_chunks(lines, 0, len(lines), CHUNK_SIZE))

    chunks = []

    def add_block(start, end):
        width = CHUNK_SIZE if end - start > 2 * CHUNK_SIZE else 2 * CHUNK_SIZE
        chunks.extend(_line_chunks(lines, start, end, width))

    previous = 0
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            first = node.decorator_list[0].lineno if node.decorator_list else node.lineno
            add_block(previous, first - 1)
            add_block(first - 1, node.end_lineno)
            previous = node.end_lineno
    add_block(previous, len(lines))
    return chunks


def chunk_non_python_file(filepath: Path):
    lines = filepath.read_text(encoding="utf-8", errors="ignore").splitlines()
    chunks = []
    start = 0
    for end, line in enumerate(lines, start=1):
        length = end - start
        if length == 2 * CHUNK_SIZE or (length >= CHUNK_SIZE and not line.strip()):
            chunks.extend(_line_chunks(lines, start, end, 2 * CHUNK_SIZE))
            start = end
    chunks.extend(_line_chunks(lines, start, len(lines), 2 * CHUNK_SIZE))
    return chunks


def index_single_file(filepath: Path, folder: str, goal_id: str):
    try:
        from scoped_memory import SECRET

        root = Path(folder).resolve()
        relative = filepath.relative_to(root)
        col = _get_project_col()
        str_path = str(filepath.resolve())
        if not filepath.exists() or not filepath.is_file():
            return None

        # Avoid massive files (>5MB)
        if filepath.stat().st_size > 5 * 1024 * 1024:
            return None

        if filepath.suffix.lower() == ".py":
            chunks = chunk_python_file(filepath)
        else:
            chunks = chunk_non_python_file(filepath)

        docs = []
        metadatas = []
        ids = []

        for idx, (chunk_text, start_line, end_line) in enumerate(chunks):
            if SECRET.search(chunk_text):
                continue
            label = f"# [{relative.as_posix()} lines {start_line}-{end_line}]"
            docs.append(f"{label}\n{chunk_text}")
            meta = {"file": str_path, "folder": str(root)}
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

        return len(docs)
    except Exception as exc:
        print(f"[Watcher] Could not index {filepath.name} ({type(exc).__name__}). Will retry.")
        return None


def indexed_name(path):
    return path.suffix.lower() in INDEXED_EXTENSIONS or path.name.casefold() in ENV_TEMPLATES


def indexable(path):
    try:
        return indexed_name(path) and path.is_file() and path.stat().st_size <= 5 * 1024 * 1024
    except OSError:
        return False


def sync_all_goals(folders=None, *, stop_requested=None):
    folders = configured_folders() if folders is None else folders
    try:
        cache = json.loads(INDEX_CACHE_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        cache = {}
    if not isinstance(cache, dict):
        cache = {}
    current = {}
    found = set()
    col = _get_project_col()
    existing = col.get(include=["metadatas"])
    indexed_files = {
        (metadata.get("folder"), metadata.get("file"))
        for metadata in (existing.get("metadatas") or [])
        if isinstance(metadata, dict)
    }
    for folder, goal in folders.items():
        root = Path(folder)
        for file in ProjectPaths(root).walk(root):
            if stop_requested is not None and stop_requested.is_set():
                return False
            if file == INDEX_CACHE_FILE or not indexable(file):
                continue
            try:
                stat = file.stat()
            except FileNotFoundError:
                continue
            key = json.dumps([folder, str(file)])
            base_revision = [stat.st_mtime_ns, stat.st_size, goal, CHUNK_FORMAT_VERSION]
            found.add((folder, str(file)))
            cached = cache.get(key)
            cache_valid = (
                isinstance(cached, list)
                and len(cached) == 5
                and cached[:4] == base_revision
                and type(cached[4]) is int
                and cached[4] >= 0
                and (cached[4] == 0 or (folder, str(file)) in indexed_files)
            )
            if cache_valid:
                current[key] = cached
            else:
                doc_count = index_single_file(file, folder, goal)
                if doc_count is not None:
                    current[key] = [*base_revision, doc_count]

    # Only remove stale entries after a complete scan.
    if stop_requested is not None and stop_requested.is_set():
        return False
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
            if not (event.is_directory or path.name == ".gitignore" or indexed_name(path)):
                continue
            try:
                relative = path.relative_to(self.root)
                if ProjectPaths(self.root).resolve(relative) != path:
                    continue
            except (OSError, ValueError):
                continue
            self.changed.set()
            return


def _watcher_loop(stop_requested):
    changed = threading.Event()
    observer = Observer()
    observer.start()
    previous = None
    retry = True
    backoff = 30
    try:
        while not stop_requested.is_set():
            try:
                folders = configured_folders()
                if folders != previous:
                    observer.unschedule_all()
                    for folder in folders:
                        observer.schedule(ProjectFileHandler(Path(folder), changed), folder, recursive=True)
                    previous = folders
                    retry = True
                if changed.is_set() or retry:
                    if folders and not ollama_online():
                        stop_requested.wait(backoff)
                        backoff = min(300, backoff * 2)
                        continue
                    backoff = 30
                    changed.clear()
                    retry = not sync_all_goals(folders, stop_requested=stop_requested)
            except Exception as exc:
                print(f"[Watcher] Project sync will retry ({type(exc).__name__}).")
                retry = True
            # Coalesce consecutive writes and reread project settings even without file events.
            stop_requested.wait(5 if not retry else 15)
    finally:
        observer.stop()
        observer.join()


def start_background_watcher(*, ready=None):
    """Optionally wait for the desktop page, then watch until stopped."""
    stop_requested = threading.Event()

    def watch():
        if ready is not None:
            ready.wait()
        if not stop_requested.is_set():
            _watcher_loop(stop_requested)

    thread = threading.Thread(target=watch, name="Voices project watcher", daemon=True)
    thread.start()

    def stop():
        stop_requested.set()
        if ready is not None:
            ready.set()  # The window may close before the first page loads.
        thread.join()

    return stop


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


def get_relevant_chunks(folders: list, query: str, *, top_k: int = TOP_K_CHUNKS, verify_current=False) -> str:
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
    except Exception:
        return ""
        
    if not results.get("documents") or not results["documents"][0]:
        return ""
        
    documents = results["documents"][0]
    distances = results.get("distances", [[]])[0]
    metadatas = results.get("metadatas", [[]])[0]
    visible_files = set()
    for folder in folder_strings:
        root = Path(folder)
        paths = [Path(meta["file"]) for meta in metadatas
                 if meta.get("folder") == folder and isinstance(meta.get("file"), str)]
        try:
            candidates = ProjectPaths(root).candidates(
                file.relative_to(root) for file in paths if file.is_relative_to(root)
            )
        except (OSError, ValueError):
            continue
        visible_files.update((folder, str(file)) for file in candidates.values() if indexable(file))
    
    scored_candidates = []
    verified = {}
    
    for idx, doc in enumerate(documents):
        if idx >= len(metadatas):
            continue
        metadata = metadatas[idx]
        if (metadata.get("folder"), metadata.get("file")) not in visible_files:
            continue
        if verify_current:
            from scoped_memory import SECRET
            source = Path(metadata["file"])
            if source not in verified:
                try:
                    if source.stat().st_size > 5 * 1024 * 1024:
                        continue
                    chunks = chunk_python_file(source) if source.suffix.lower() == ".py" else chunk_non_python_file(source)
                    relative = source.relative_to(metadata["folder"]).as_posix()
                    verified[source] = {f"# [{relative} lines {start}-{end}]\n{text}"
                                        for text,start,end in chunks if not SECRET.search(text)}
                except (ValueError, OSError):
                    verified[source] = set()
            if doc not in verified[source]:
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
