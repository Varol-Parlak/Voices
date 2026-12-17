"""Small explicit memories, scoped to an account, a project or one chat."""
import re
import time
from uuid import UUID

SCHEMA = """
CREATE TABLE IF NOT EXISTS memories (
    scope TEXT, owner TEXT, body TEXT NOT NULL, modified REAL, source TEXT,
    PRIMARY KEY(scope,owner)
);
"""
SECRET = re.compile(r"(?i)(?:api[_-]?key|access[_-]?token|password|secret)\s*[:=]|-----BEGIN .*PRIVATE KEY|\bsk-[A-Za-z0-9_-]{16,}")


def owners(project, conversation):
    ids = {"personal":"local"}
    if project:
        ids["project"] = project
    if conversation:
        ids["conversation"] = str(UUID(conversation))
    return ids


def read(db, project, conversation):
    entries = []
    for scope,key in owners(project,conversation).items():
        entry = db.execute("SELECT * FROM memories WHERE scope=? AND owner=?",(scope,key)).fetchone()
        if entry:
            entries.append(dict(entry))
    return entries


def save(db, project, conversation, scope, text):
    if not isinstance(scope,str) or scope not in owners(project,conversation):
        raise ValueError("Select a valid memory scope.")
    if not isinstance(text,str) or len(text)>2000 or SECRET.search(text) or "\0" in text:
        raise ValueError("Keep memory below 2,000 characters and remove credentials.")
    owner = owners(project,conversation)[scope]
    if not text.strip():
        db.execute("DELETE FROM memories WHERE scope=? AND owner=?",(scope,owner))
    else:
        db.execute("INSERT OR REPLACE INTO memories VALUES(?,?,?,?,?)",
                   (scope,owner,text.strip(),time.time(),"user"))


def context(db, project, conversation):
    records = read(db,project,conversation)
    text = "\n".join(f"{r['scope']} ({r['source']}, {time.strftime('%Y-%m-%d',time.localtime(r['modified']))}): {r['body']}"
                     for r in records)
    return text, [{"source":r["scope"],"tokens":round(len(r["body"])/3.5)} for r in records]
