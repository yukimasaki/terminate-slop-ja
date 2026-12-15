import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SKILL = Path(__file__).resolve().parents[1] / "skills" / "terminate-slop-ja"
SCRIPT = SKILL / "scripts" / "count_terms.py"


class CountTerms(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.docs = self.root / "資料"
        self.docs.mkdir()
        self.terms = self.root / "terms.json"

    def run_cli(self, terms, *paths):
        self.terms.write_text(json.dumps(terms), encoding="utf-8")
        return subprocess.run(
            [sys.executable, str(SCRIPT), "--terms", str(self.terms), *paths],
            cwd=self.root, encoding="utf-8", capture_output=True,
        )

    def count(self, terms, *paths):
        result = self.run_cli(terms, *paths)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def test_positions_and_file_counts(self):
        a = self.docs / "手順 1.md"
        a.write_text("前：外す、外す。\n\n外した。\n", encoding="utf-8")
        (self.docs / "b.md").write_text("外す", encoding="utf-8")
        terms = {"解除": ["外", "外す", "外した"], "削除": ["削除"]}
        result = self.count(terms, self.docs, a)
        self.assertEqual(result, self.count(terms, self.docs, a))
        self.assertEqual(result["files"], 2)
        item = result["terms"]["解除"]
        self.assertEqual((item["count"], item["files"]), (4, 2))
        self.assertEqual(
            [(h["line"], h["column"], h["match"]) for h in item["hits"]
             if Path(h["path"]).name == a.name],
            [(1, 3, "外す"), (1, 6, "外す"), (3, 1, "外した")],
        )
        self.assertEqual(result["terms"]["削除"], {"files": 0, "count": 0, "hits": []})

    def test_markdown(self):
        source = ("> 入口\n- > 入口\n```txt\n入口\n```\n~~~\n入口\n~~~\n"
                  "`入口` [入口](./入口.md)\nhttps://example.org/入口\n"
                  "``a`入口`` 入口\n")
        (self.docs / "a.md").write_text(source, encoding="utf-8")
        hits = self.count({"語": ["入口"]}, self.docs)["terms"]["語"]["hits"]
        self.assertEqual([(h["line"], h["column"]) for h in hits], [(9, 7), (11, 10)])

    def test_literal_and_independent_groups(self):
        (self.docs / "a.md").write_text("a.b axb", encoding="utf-8")
        result = self.count({"a": ["a.b"], "b": ["a.b"]}, self.docs)
        self.assertEqual([entry["count"] for entry in result["terms"].values()], [1, 1])

    def test_skips_unrelated_files(self):
        for name in (".git", "node_modules"):
            (self.docs / name).mkdir()
            (self.docs / name / "x.md").write_text("札", encoding="utf-8")
        (self.docs / "file.txt").write_text("札", encoding="utf-8")
        (self.docs / "ok.md").write_text("札", encoding="utf-8")
        (self.docs / "loop").symlink_to(self.docs, target_is_directory=True)
        self.assertEqual(self.count({"札": ["札"]}, self.docs)["files"], 1)

    def test_bad_inputs(self):
        for terms in ({"test": [""]}, {"test": "abc"}, {"test": []}):
            self.assertNotEqual(self.run_cli(terms, self.docs).returncode, 0)
        self.assertNotEqual(self.run_cli({"test": ["abc"]}, "missing.md").returncode, 0)

    def test_bundled_forms(self):
        terms = json.loads((SKILL / "references" / "terms.json").read_text(encoding="utf-8"))
        (self.docs / "a.md").write_text("導入したい。入れたい。入れる。回した。", encoding="utf-8")
        result = self.count(terms, self.docs)["terms"]
        self.assertEqual([h["match"] for h in result["入れる"]["hits"]], ["入れたい", "入れる"])
        self.assertEqual(result["回す"]["count"], 1)

    def test_reference_links_and_fenced_list(self):
        text = ("[入口][入口]\n\n[入口]: /入口\n\n"
                "- ```\n  入口\n  ```\n"
                "1. > 入口\n"
                "[入口](docs/入口(入口).md) と 入口\n")
        (self.docs / "links.md").write_text(text, encoding="utf-8")
        hits = self.count({"語": ["入口"]}, self.docs)["terms"]["語"]["hits"]
        self.assertEqual([h["line"] for h in hits], [1, 9, 9])

    def test_reconcile_counts_across_documents(self):
        for name, content in [("a.md", "連携を外す。外しても履歴は残る。\n外さない。"),
                              ("b.md", "共有を外す。\n共有を戻す。")]:
            (self.docs / name).write_text(content, encoding="utf-8")
        terms = {"操作": ["外す", "外して", "外さない", "戻す"]}
        counts = self.count(terms, self.docs)["terms"]["操作"]
        self.assertEqual((counts["count"], counts["files"]), (5, 2))
        self.assertEqual(len(counts["hits"]), counts["count"])
        for hit in counts["hits"]:
            line = (self.root / hit["path"]).read_text(encoding="utf-8").splitlines()[hit["line"] - 1]
            self.assertTrue(line.startswith(hit["match"], hit["column"] - 1))

    def test_block_boundaries(self):
        cases = [
            ("    ```sh\n    echo 入口\n\n入口を開く。", [4]),
            ("# 見出しに単独の `\n入口を確認する。\n# 別の見出しに単独の `\n入口を開く。", [2, 4]),
            ("操作中の表示です。\n[入口]: 未設定", [2]),
            ("# 見出し\n[入口]: 未設定\n\n入口", [4]),
            ("本文\n    入口は本文の続き\n\n    入口はコード\n入口", [2, 5]),
            ("- 項目\n    ```sh\n    入口\n    ```\n    入口", [5]),
        ]
        for text, expected in cases:
            with self.subTest(text=text):
                (self.docs / "blocks.md").write_text(text, encoding="utf-8")
                hits = self.count({"語": ["入口"]}, self.docs)["terms"]["語"]["hits"]
                self.assertEqual([hit["line"] for hit in hits], expected)
