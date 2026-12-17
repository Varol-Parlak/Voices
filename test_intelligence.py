import tempfile
import unittest
from pathlib import Path
from uuid import uuid4

from code_intelligence import navigate, excerpts
from context_budget import task_system
from tasks import Tasks
import scoped_memory


class IntelligenceTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()

    def test_symbols_and_live_revision(self):
        path = self.root / "example.py"
        path.write_text("def new_name():\n    return 2\nnew_name()\n")
        (self.root / ".env").write_text("new_name=secret")
        args = dict(path="example.py",operation="definition",line=3,column=2)
        result = navigate(self.root,args,lambda:None)
        self.assertEqual(result["locations"][0]["line"],1)
        path.write_text("def renamed_again():\n    pass\n")
        self.assertNotIn("new_name",excerpts(self.root,"new_name",lambda:None))
        self.assertIn("renamed_again",excerpts(self.root,"renamed_again",lambda:None))
        with self.assertRaises(ValueError):
            navigate(self.root,dict(args,path=".env"),lambda:None)

    def test_memory_scope_and_corrections(self):
        store = Tasks(self.root / "tasks.db")
        chat, other = str(uuid4()), str(uuid4())
        with store.transaction() as db:
            scoped_memory.save(db,"a",chat,"conversation","Use tabs")
            scoped_memory.save(db,"a",chat,"project","Python")
            with self.assertRaises(ValueError):
                scoped_memory.save(db,"a",chat,"personal","PASSWORD=example")
            self.assertEqual(scoped_memory.read(db,"b",other),[])
            self.assertEqual(len(scoped_memory.read(db,"a",other)),1)
            context,_ = scoped_memory.context(db,"a",chat)
            self.assertIn("Use tabs",task_system(dict(system="",memory=context)))
            self.assertIn("Keep desktop",task_system(dict(system="",corrections=["Keep desktop"])))
            scoped_memory.save(db,"a",chat,"conversation","")
            self.assertEqual(len(scoped_memory.read(db,"a",chat)),1)
