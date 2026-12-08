import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from contextpilot.intent import technical_terms, classify_intent
from contextpilot.search import smart_search
from contextpilot.ranking import rank_files
from contextpilot.indexer import build_index, query_index_for_file

class ContextTests(unittest.TestCase):
    def test_turkish_terms(self):
        terms = technical_terms("Kullanıcı giriş ekranına güvenlik doğrulaması ekle")
        for term in ("user", "login", "security", "validation"):
            self.assertIn(term, terms)
        self.assertEqual(classify_intent("Buton rengini değiştir")["mode"], "fast")

    def test_search_path_and_ranking(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            (root / "src").mkdir()
            (root / "src" / "login.py").write_text("def login(): pass\n# user auth", encoding="utf-8")
            (root / "other.py").write_text("# login", encoding="utf-8")
            with patch("contextpilot.search.command_exists", return_value=False):
                self.assertEqual(smart_search(root, "LOGIN", "src").files, ["src/login.py"])
                self.assertEqual(rank_files(root, "Kullanıcı giriş ekranı")[0], "src/login.py")
                with self.assertRaises(ValueError):
                    smart_search(root, "x", "..")

    def test_incremental_index(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            p = root / "example.py"
            p.write_text("def first(): pass\n", encoding="utf-8")
            build_index(root)
            with patch("contextpilot.indexer.extract_symbols_from_file") as extractor:
                build_index(root)
                extractor.assert_not_called()
            p.write_text("def second_longer(): pass\n", encoding="utf-8")
            build_index(root)
            self.assertIn("second_longer", [s["name"] for s in query_index_for_file(root, "example.py")["symbols"]])
            p.unlink()
            build_index(root)
            self.assertIsNone(query_index_for_file(root, "example.py"))

if __name__ == "__main__":
    unittest.main()
