import contextlib
import io
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from harnesstat import agentnote

ROOT = Path(__file__).resolve().parent.parent
FILES = (".claude/CLAUDE.md", ".codex/AGENTS.md", ".config/opencode/AGENTS.md", ".gemini/GEMINI.md")
OLD = (b"<!-- harnesstat:begin -->\n## AI usage stats\n\n"
       b"For token, request or cost statistics across Claude Code, Codex, opencode and agy, run `harnesstat week --json` "
       b"(also: `today`, `month`, `report --days N --by tool|model|day|project`). Dashboard: `harnesstat serve`.\n"
       b"<!-- harnesstat:end -->")
NEW = (b"# harnesstat: brief begin\n## AI usage stats\n\n"
       b"To answer a question about token, request or cost usage across Claude Code, Codex, opencode and agy, "
       b"run `harnesstat brief --json` and quote its `answer` field in full, including any \"partial\" or \"stale\" warning.\n"
       b"# harnesstat: brief end")
USER = b"# My rules\n\nBe terse.\n\nSecond paragraph \xc3\xa9 with utf-8.\r\nand a CRLF line\n"


class Base(unittest.TestCase):
    def setUp(self):
        self.home = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.home, True)

    def file(self, rel=FILES[0], data=None):
        path = self.home / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        if data is not None:
            path.write_bytes(data)
        return path

    def run_note(self, *paths):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            status = agentnote.main([str(p) for p in paths])
        return status, out.getvalue(), err.getvalue()


class ConstantsTest(unittest.TestCase):
    def test_blocks_are_what_this_file_expects(self):
        self.assertEqual(agentnote.OLD_BLOCK, OLD)
        self.assertEqual(agentnote.BLOCK, NEW)

    def test_the_note_says_brief_and_never_week_or_a_replacement(self):
        text = agentnote.NOTE.decode()
        self.assertIn("harnesstat brief --json", text)
        self.assertIn("`answer`", text)
        self.assertNotIn("week", text)
        self.assertNotIn("profile", text)
        self.assertNotIn("replace", text.lower())


class InstallTest(Base):
    def test_fresh_append_for_each_harness_file(self):
        for rel in FILES:
            with self.subTest(rel=rel):
                path = self.file(rel, USER)
                status, out, err = self.run_note(path)
                self.assertEqual((status, err), (0, ""))
                self.assertIn(f"agent hint: {path}", out)
                self.assertEqual(path.read_bytes(), USER + b"\n" + NEW + b"\n")

    def test_missing_file_is_created_with_the_block(self):
        path = self.file()
        self.run_note(path)
        self.assertEqual(path.read_bytes(), b"\n" + NEW + b"\n")
        self.assertFalse(Path(f"{path}.bak").exists())  # there was no original to keep

    def test_old_block_is_replaced_in_place_and_the_rest_is_byte_identical(self):
        before, after = b"intro\r\n\xff binary-ish bytes\n\n", b"\n\n## Later section\ntext without final newline"
        path = self.file(data=before + OLD + after)
        self.run_note(path)
        self.assertEqual(path.read_bytes(), before + NEW + after)

    def test_marked_block_replaces_only_the_text_between_the_markers(self):
        stale = b"# harnesstat: brief begin\nsome older wording\nof the note\n# harnesstat: brief end"
        before, after = b"top\n", b"\ntail \xc3\xa9\n"
        path = self.file(data=before + stale + after)
        self.run_note(path)
        self.assertEqual(path.read_bytes(), before + NEW + after)

    def test_user_text_outside_the_block_is_preserved_in_every_case(self):
        for block in (b"", OLD, NEW, b"# harnesstat: brief begin\nx\n# harnesstat: brief end"):
            with self.subTest(block=block[:20]):
                path = self.file(data=USER + block + USER)
                self.run_note(path)
                data = path.read_bytes()
                self.assertTrue(data.startswith(USER), data)
                self.assertIn(USER, data[len(USER):])
                self.assertEqual(data.count(b"harnesstat: brief begin"), 1)

    def test_edited_old_block_is_untouched_and_gets_a_hint_on_stderr(self):
        edited = OLD.replace(b"opencode and agy", b"opencode and agy and more")
        original = USER + edited + b"\n"
        path = self.file(data=original)
        status, out, err = self.run_note(path)
        self.assertEqual(path.read_bytes(), original)
        self.assertEqual((status, out), (0, ""))
        self.assertIn(str(path), err)
        self.assertIn("left untouched", err)
        self.assertFalse(Path(f"{path}.bak").exists())

    def test_begin_marker_without_an_end_is_left_alone(self):
        original = USER + b"# harnesstat: brief begin\nhalf a block\n"
        path = self.file(data=original)
        self.run_note(path)
        self.assertEqual(path.read_bytes(), original)

    def test_running_twice_gives_identical_bytes_and_a_single_backup(self):
        for rel, start in zip(FILES, (USER, USER + OLD + b"\n", USER + NEW + b"\n")):
            with self.subTest(start=start[-12:]):
                path = self.file(rel, start)
                self.run_note(path)
                first = path.read_bytes()
                stamp = path.stat().st_mtime_ns
                self.run_note(path)
                self.assertEqual(path.read_bytes(), first)
                self.assertEqual(path.stat().st_mtime_ns, stamp)  # nothing was rewritten
                if start != USER + NEW + b"\n":
                    self.assertEqual(Path(f"{path}.bak").read_bytes(), start)
                for leftover in path.parent.iterdir():
                    self.assertFalse(leftover.name.endswith(".tmp"), leftover)

    def test_backup_is_written_once_and_never_overwritten(self):
        path = self.file(data=USER + OLD + b"\n")
        self.run_note(path)
        path.write_bytes(path.read_bytes().replace(b"brief --json", b"brief --json "))  # a later change: stale wording again
        self.run_note(path)
        self.assertEqual(Path(f"{path}.bak").read_bytes(), USER + OLD + b"\n")

    def test_mode_is_preserved(self):
        if sys.platform == "win32":
            self.skipTest("POSIX permission bits")
        path = self.file(data=USER)
        path.chmod(0o640)
        self.run_note(path)
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o640)

    def test_symlinked_file_keeps_its_link_and_the_target_is_updated(self):
        if sys.platform == "win32":
            self.skipTest("symlinks need privileges on Windows")
        real = self.file("dotfiles/CLAUDE.md", USER)
        link = self.home / ".claude" / "CLAUDE.md"
        link.parent.mkdir(parents=True)
        link.symlink_to(real)
        self.run_note(link)
        self.assertTrue(link.is_symlink())
        self.assertEqual(os.readlink(link), str(real))
        self.assertEqual(real.read_bytes(), USER + b"\n" + NEW + b"\n")
        self.assertEqual(Path(f"{real}.bak").read_bytes(), USER)  # next to the real file, not next to the link
        self.assertFalse(Path(f"{link}.bak").exists())

    def test_write_failure_leaves_the_original_and_no_temp_file(self):
        original = USER + OLD + b"\n"
        path = self.file(data=original)
        with mock.patch.object(agentnote.os, "replace", side_effect=PermissionError(13, "denied", str(path))):
            status, out, err = self.run_note(path)
        self.assertEqual(path.read_bytes(), original)
        self.assertEqual((status, out), (1, ""))
        self.assertEqual(err, f"agent hint failed: {path} (PermissionError)\n")  # type only, the message could carry more
        self.assertEqual(sorted(p.name for p in path.parent.iterdir()), sorted([path.name, path.name + ".bak"]))

    def test_failure_while_writing_the_temp_file_leaves_the_original(self):
        original = USER
        path = self.file(data=original)
        with mock.patch.object(agentnote.os, "fsync", side_effect=OSError(5, "io")):
            self.run_note(path)
        self.assertEqual(path.read_bytes(), original)
        self.assertEqual([p for p in path.parent.iterdir() if p.name.endswith(".tmp")], [])

    def test_temp_file_is_created_next_to_the_target(self):
        path = self.file(data=USER)
        with mock.patch.object(agentnote.tempfile, "mkstemp", wraps=agentnote.tempfile.mkstemp) as spy:
            self.run_note(path)
        self.assertEqual(Path(spy.call_args.kwargs["dir"]), path.resolve().parent)


@unittest.skipIf(sys.platform == "win32", "install.sh needs bash")
class InstallScriptTest(Base):
    """The real script, in a temp HOME, with stand-ins for systemctl and python3 so nothing outside it is touched."""

    def run_script(self, *flags):
        bin_dir = self.home / "fakebin"
        bin_dir.mkdir(exist_ok=True)
        (bin_dir / "systemctl").write_text("#!/bin/sh\nexit 0\n")
        (bin_dir / "systemctl").chmod(0o755)
        if not (bin_dir / "python3").exists():
            (bin_dir / "python3").symlink_to(sys.executable)
        env = {"HOME": str(self.home), "PATH": f"{bin_dir}:/usr/bin:/bin"}
        return subprocess.run(["bash", str(ROOT / "install.sh"), *flags], env=env, capture_output=True, text=True, timeout=120)

    def test_agents_flag_handles_every_harness_file_and_is_idempotent(self):
        states = {FILES[0]: USER, FILES[1]: USER + OLD + b"\n", FILES[2]: USER + b"\n" + OLD.replace(b"agy", b"agi") + b"\n"}
        for rel, data in states.items():
            self.file(rel, data)
        (self.home / ".gemini").mkdir()  # directory exists, file does not
        (self.home / ".config" / "other").mkdir(parents=True)
        first = self.run_script("--agents")
        self.assertEqual(first.returncode, 0, first.stderr)
        after = {rel: (self.home / rel).read_bytes() for rel in FILES if (self.home / rel).exists()}
        self.assertEqual(after[FILES[0]], USER + b"\n" + NEW + b"\n")
        self.assertEqual(after[FILES[1]], USER + NEW + b"\n")
        self.assertEqual(after[FILES[2]], states[FILES[2]])  # edited old block: untouched
        self.assertIn("left untouched", first.stderr)
        self.assertEqual(after[FILES[3]], b"\n" + NEW + b"\n")
        second = self.run_script("--agents")
        self.assertEqual(second.returncode, 0, second.stderr)
        self.assertEqual({rel: (self.home / rel).read_bytes() for rel in after}, after)

    def test_directories_that_do_not_exist_are_skipped(self):
        result = self.run_script("--agents")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse((self.home / ".claude").exists())


if __name__ == "__main__":
    unittest.main()
