"""Indexed conversation metadata. Original task and event rows remain authoritative."""
import json
import os
import sqlite3
import uuid
from contextlib import closing
from pathlib import Path

MIXED = "<multiple>"
SCHEMA = """
CREATE TABLE IF NOT EXISTS chats (
    id TEXT PRIMARY KEY, root TEXT NOT NULL, title TEXT NOT NULL, latest TEXT NOT NULL,
    updated REAL NOT NULL, turns INTEGER NOT NULL, pinned INTEGER DEFAULT 0,
    archived INTEGER DEFAULT 0, parent TEXT, workspace TEXT
);
CREATE INDEX IF NOT EXISTS chats_sidebar ON chats(root, archived, pinned DESC, updated DESC, id);
CREATE INDEX IF NOT EXISTS chats_recent ON chats(archived, pinned DESC, updated DESC, id);
CREATE TABLE IF NOT EXISTS chat_migration (version INTEGER PRIMARY KEY, through_row INTEGER);
INSERT OR IGNORE INTO chat_migration VALUES (1, 0);
CREATE TRIGGER IF NOT EXISTS chat_activity AFTER UPDATE OF status ON tasks BEGIN
    UPDATE chats SET updated=NEW.updated WHERE id=NEW.conversation AND latest=NEW.id;
END;
"""


def backup_legacy(path):
    if not path.is_file():
        return
    backup = path.with_name(path.name + ".before-chats-v1")
    with closing(sqlite3.connect(path)) as source:
        tables = {r[0] for r in source.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if "tasks" not in tables or "chats" in tables or backup.exists():
            return
        temp = backup.with_suffix(".tmp-" + uuid.uuid4().hex)
        with closing(sqlite3.connect(temp)) as target:
            source.backup(target)
            if target.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                raise ValueError("Cannot verify the history backup.")
        temp.replace(backup)


def project_id(root):
    if not root:
        return "general"
    if root == MIXED:
        return "mixed"
    return str(uuid.uuid5(uuid.NAMESPACE_URL, os.path.normcase(root)))


def index_chat(db, conversation):
    rows = db.execute("""SELECT id,updated,json_extract(data,'$.project') AS root,
        substr(json_extract(data,'$.prompt'),1,72) AS title FROM tasks
        WHERE conversation=? ORDER BY created,rowid""", (conversation,)).fetchall()
    if not rows:
        return
    root = rows[0]["root"] or ""
    if any((row["root"] or "") != root for row in rows):
        root = MIXED
    db.execute("""INSERT INTO chats(id,root,title,latest,updated,turns) VALUES(?,?,?,?,?,?)
        ON CONFLICT(id) DO UPDATE SET root=excluded.root, latest=excluded.latest,
        updated=excluded.updated, turns=excluded.turns""",
               (conversation, root, rows[0]["title"] or "Conversation", rows[-1]["id"],
                rows[-1]["updated"], len(rows)))


def chat_for_write(db, conversation, root):
    row = db.execute("SELECT * FROM chats WHERE id=?", (conversation,)).fetchone()
    if not row:
        index_chat(db, conversation)
        row = db.execute("SELECT * FROM chats WHERE id=?", (conversation,)).fetchone()
    if row and (row["root"] != root or row["archived"]):
        raise ValueError("Restore this conversation or start a new chat in the selected project.")
    if db.execute("""SELECT 1 FROM tasks WHERE conversation=? AND status IN
            ('running','queued','waiting','cancelling','question')""", (conversation,)).fetchone():
        raise ValueError("A turn is already active in this conversation.")
    return row


class Conversations:
    def __init__(self, transaction):
        self.transaction = transaction

    def migrate(self):
        # Invoked lazily by the sidebar. Commit each batch independently for crash recovery.
        while True:
            with self.transaction() as db:
                cursor = db.execute("SELECT through_row FROM chat_migration WHERE version=1").fetchone()[0]
                rows = db.execute("SELECT rowid,conversation FROM tasks WHERE rowid>? ORDER BY rowid LIMIT 100",
                                  (cursor,)).fetchall()
                if not rows:
                    return
                for chat in {row["conversation"] for row in rows}:
                    if not db.execute("SELECT 1 FROM chats WHERE id=?", (chat,)).fetchone():
                        index_chat(db, chat)
                db.execute("UPDATE chat_migration SET through_row=? WHERE version=1", (rows[-1]["rowid"],))

    def projects(self, roots, archived=False):
        self.migrate()
        with self.transaction(write=False) as db:
            counts = {row["root"]: row for row in db.execute(
                "SELECT root,count(*) AS n,max(updated) AS recent FROM chats WHERE archived=? GROUP BY root",
                (archived,))}
        result = []
        paths = set(roots) | set(counts) | {""}
        names = [Path(root).name.casefold() for root in paths]
        for root in paths:
            name = Path(root).name
            if names.count(name.casefold()) > 1:
                name += " · " + str(Path(root).parent)
            label = {"": "General chats", MIXED: "Multiple projects"}.get(root, name)
            result.append(dict(id=project_id(root), root=root, label=label, available=not root or root in roots,
                               count=counts[root]["n"] if root in counts else 0,
                               updated=counts[root]["recent"] if root in counts else 0))
        return sorted(result, key=lambda p: (not p["root"], -p["updated"], p["label"]))

    def update(self, chat, changes):
        if not isinstance(changes, dict) or not changes or changes.keys() - {"title", "pinned", "archived"}:
            raise ValueError("Unknown chat setting.")
        with self.transaction() as db:
            row = db.execute("SELECT * FROM chats WHERE id=?", (chat,)).fetchone()
            if not row:
                raise KeyError(chat)
            values = dict(row)
            for key, value in changes.items():
                if key == "title":
                    if not isinstance(value, str) or not 1 <= len(value.strip()) <= 120:
                        raise ValueError("Use a title of 1 to 120 characters.")
                    value = value.strip()
                elif type(value) is not bool:
                    raise ValueError("Expected a boolean.")
                values[key] = value
            db.execute("UPDATE chats SET title=:title,pinned=:pinned,archived=:archived WHERE id=:id", values)

    def page(self, args, projects):
        self.migrate()
        query = args.get("q", "").strip().casefold()
        offset = int(args.get("offset", "0"))
        if not 0 <= offset < 2**63:
            raise ValueError("Invalid offset.")
        filters = ["archived=?"]
        params = [args.get("archived") == "1"]
        if args.get("project"):
            filters.append("project_id(root)=?")
            params.append(args["project"])
        if query:
            filters.append("""(matches(title,root) OR c.id IN (SELECT conversation FROM tasks
                WHERE matches(json_extract(data,'$.prompt'),json_extract(data,'$.project'))))""")
        if args.get("cursor"):
            try:
                pinned, stamp, chat = json.loads(args["cursor"])
                params.extend([-int(pinned), -float(stamp), str(uuid.UUID(chat))])
            except (ValueError, TypeError, OverflowError):
                raise ValueError("Invalid history cursor.") from None
            filters.append("(-pinned,-c.updated,c.id) > (?,?,?)")
        with self.transaction(write=False) as db:
            def matches(title, root):
                label = projects.get(root, "").replace("_", " ")
                return query in f"{title} {label} {Path(root or '').name}".casefold()

            db.create_function("matches", 2, matches)
            db.create_function("project_id", 1, project_id)
            rows = db.execute("""SELECT c.id AS conversation,root AS project,title,turns,c.updated,
                pinned,archived,t.status,latest AS id FROM chats c JOIN tasks t ON t.id=c.latest WHERE """
                + " AND ".join(filters) + " ORDER BY pinned DESC,c.updated DESC,c.id LIMIT 31 OFFSET ?",
                [*params, offset]).fetchall()
        items = [dict(r) for r in rows[:30]]
        cursor = None
        if len(rows) > 30:
            last = items[-1]
            cursor = json.dumps([last["pinned"], last["updated"], last["conversation"]])
        return dict(items=items, more=bool(cursor), cursor=cursor)

    def transcript(self, chat, before):
        with self.transaction(write=False) as db:
            rows = db.execute("""SELECT rowid AS seq,id,status,json_extract(data,'$.project') AS project,
                json_extract(data,'$.prompt') AS prompt,json_extract(data,'$.answer') AS answer
                FROM tasks WHERE conversation=? AND rowid<? ORDER BY rowid DESC LIMIT 11""",
                (chat, int(before or 2**63-1))).fetchall()
        return dict(items=[dict(row) for row in reversed(rows[:10])], more=len(rows)>10)
