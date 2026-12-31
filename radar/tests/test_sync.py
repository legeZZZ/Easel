import json
import tempfile
import unittest
from pathlib import Path
from scripts.sync import START, classify, safe_link, update


class SyncTests(unittest.TestCase):
    def test_dynamic_data_cannot_close_script(self):
        with tempfile.TemporaryDirectory() as tmp:
            file = Path(tmp) / "sample.html"
            file.write_text("before" + START + "null</script>after")
            record = {"title": "</script><script>alert(1)</script>"}
            update(file, record)
            text = file.read_text()
            self.assertEqual(text.count("</script>"), 1)
            self.assertEqual(json.loads(text.split(START)[1].split("</script>")[0]), record)
            self.assertTrue(text.endswith("after"))
            first = file.stat().st_ino
            update(file, record)
            self.assertEqual(file.stat().st_ino, first)

    def test_link_and_missing_marker(self):
        for url in ("javascript:alert(1)", "file:///tmp", "http://user@example.com", "//example.com"):
            self.assertEqual(safe_link(url), "")
        with tempfile.TemporaryDirectory() as tmp:
            file = Path(tmp) / "sample.html"
            file.write_text("other")
            with self.assertRaises(ValueError):
                update(file, {})
            self.assertEqual(file.read_text(), "other")

    def test_categories(self):
        for title, cat in (("养老保险",4), ("门诊医保",2), ("寒潮",5), ("流感",1), ("重疾险",3)):
            self.assertEqual(classify({"title":title,"directions":[]})[0],cat)
        self.assertIsNone(classify({"title":"跨年晚会","directions":[]}))
