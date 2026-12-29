import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from team import review


def repo(before: dict, after: dict) -> Path:
    root = Path(tempfile.mkdtemp())

    def write(files):
        for name, body in files.items():
            (root / name).parent.mkdir(parents=True, exist_ok=True)
            (root / name).write_text(body)

    def git(*args):
        subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *args],
                       cwd=root, check=True, capture_output=True)

    git("init", "-q")
    write(before)
    git("add", "-A")
    git("commit", "-qm", "one", "--allow-empty")
    write(after)
    return root


def body(end: str, size: int) -> str:
    return "// line of code\n" * (size // 16) + end + "\n"


class NewFilesInTheReview(unittest.TestCase):
    def test_a_long_new_file_is_shown_whole_when_the_diff_has_room(self):
        root = repo({}, {"app/Screen.kt": body("val END = 1", 40_000)})
        text, cut = review.collect_diff(root, "HEAD")
        self.assertFalse(cut)
        self.assertIn("val END = 1", text)

    def test_generated_files_are_cut_before_code(self):
        page = "docs/stitch/screens/a/index.html"
        root = repo({page: "<p>old</p>\n"},
                    {page: body("CHANGED_PAGE_END", 20_000),
                     "docs/stitch/screens/b/index.html": body("NEW_PAGE_END", 20_000),
                     "zz/Huge.kt": body("val HUGE = 1", 20_000),
                     "zz/Small.kt": "val SMALL = 1\n"})
        with mock.patch.object(review, "MAX_DIFF_CHARS", 30_000):
            text, cut = review.collect_diff(root, "HEAD")
        self.assertTrue(cut)
        self.assertIn("val HUGE = 1", text)
        self.assertIn("val SMALL = 1", text)
        self.assertNotIn("NEW_PAGE_END", text)

    def test_one_huge_new_file_does_not_hide_the_short_ones(self):
        root = repo({}, {"a/Huge.kt": body("val HUGE = 1", 60_000), "b/Small.kt": "val SMALL = 1\n"})
        with mock.patch.object(review, "MAX_DIFF_CHARS", 30_000):
            text, cut = review.collect_diff(root, "HEAD")
        self.assertTrue(cut)
        self.assertIn("val SMALL = 1", text)
        self.assertNotIn("val HUGE = 1", text)


if __name__ == "__main__":
    unittest.main()
