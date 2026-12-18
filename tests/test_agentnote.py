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
NEW = (b"<!-- harnesstat:brief begin -->\n## AI usage stats\n\n"
       b"To answer a question about token, request or cost usage across Claude Code, Codex, opencode and agy, "
       b"run `harnesstat brief --json` and quote its `answer` field in full, including any \"partial\" or \"stale\" warning.\n"
       b"<!-- harnesstat:brief end -->")
NEW_CRLF = NEW.replace(b"\n", b"\r\n")
BEGIN, END = agentnote.BEGIN, agentnote.END
USER = b"# My rules\n\nBe terse.\n\nSecond paragraph \xc3\xa9 with utf-8.\n"
BOM = b"\xef\xbb\xbf"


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

    def run_note(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            status = agentnote.main([str(a) for a in args])
        return status, out.getvalue(), err.getvalue()

    def install(self, path):
        return self.run_note(path)

    def uninstall(self, path):
        return self.run_note("--remove", path)


class ConstantsTest(unittest.TestCase):
    def test_blocks_are_what_this_file_expects(self):
        self.assertEqual(agentnote.OLD_BLOCK, OLD)
        self.assertEqual(agentnote.block(), NEW)
        self.assertEqual(agentnote.block(b"\r\n"), NEW_CRLF)

    def test_the_note_says_brief_and_nothing_about_week_serve_or_a_replacement(self):
        text = b"\n".join(agentnote.NOTE).decode()
        self.assertIn("harnesstat brief --json", text)
        self.assertIn("`answer`", text)
        for word in ("week", "serve", "profile", "replace"):
            self.assertNotIn(word, text.lower())

    def test_newline_is_the_files_own(self):
        self.assertEqual([agentnote.newline_of(d) for d in (b"", b"abc", b"a\nb\r\n", b"a\r\nb\n", b"\r\n", b"\n")],
                         [b"\n", b"\n", b"\n", b"\r\n", b"\r\n", b"\n"])


class InstallTest(Base):
    def test_fresh_append_for_each_harness_file(self):
        for rel in FILES:
            with self.subTest(rel=rel):
                path = self.file(rel, USER)
                status, out, err = self.install(path)
                self.assertEqual((status, err), (0, ""))
                self.assertIn(f"agent hint: {path}", out)
                self.assertEqual(path.read_bytes(), USER + b"\n" + NEW + b"\n")  # one blank line, then the block

    def test_empty_or_missing_file_gets_just_the_block(self):
        for data in (None, b""):
            with self.subTest(data=data):
                path = self.file(FILES[1], data)
                self.install(path)
                self.assertEqual(path.read_bytes(), NEW + b"\n")
                backup = Path(f"{path}.bak")
                self.assertEqual(backup.exists(), data is not None)  # a backup only of a file that existed
                path.unlink()
                backup.unlink(missing_ok=True)

    def test_a_missing_last_newline_is_added_before_the_blank_line(self):
        path = self.file(data=b"no newline at the end")
        self.install(path)
        self.assertEqual(path.read_bytes(), b"no newline at the end\n\n" + NEW + b"\n")

    def test_old_block_is_replaced_in_place_and_the_rest_is_byte_identical(self):
        before, after = b"intro\n\xff binary-ish bytes\n\n", b"\n\n## Later section\ntext without final newline"
        path = self.file(data=before + OLD + after)
        self.install(path)
        self.assertEqual(path.read_bytes(), before + NEW + after)

    def test_marked_block_is_replaced_in_place(self):
        stale = BEGIN + b"\nsome older wording\nof the note\n" + END
        before, after = b"top\n\n", b"\ntail \xc3\xa9\n"
        path = self.file(data=before + stale + after)
        self.install(path)
        self.assertEqual(path.read_bytes(), before + NEW + after)

    def test_crlf_file_gets_a_crlf_block_and_nothing_else_changes(self):
        original = b"line one\r\nline two\r\n\r\nlast\r\n"
        path = self.file(data=original)
        self.install(path)
        self.assertEqual(path.read_bytes(), original + b"\r\n" + NEW_CRLF + b"\r\n")
        self.uninstall(path)
        self.assertEqual(path.read_bytes(), original)

    def test_lf_file_that_contains_one_crlf_line_stays_lf(self):
        original = b"a\nb\r\nc\n"
        path = self.file(data=original)
        self.install(path)
        self.assertEqual(path.read_bytes(), original + b"\n" + NEW + b"\n")

    def test_bom_and_bom_like_bytes_survive_install_and_uninstall(self):
        original = BOM + b"first line\n" + b"middle " + BOM + b" bytes\n\xef\xbb\n"
        path = self.file(data=original)
        self.install(path)
        installed = path.read_bytes()
        self.assertTrue(installed.startswith(BOM + b"first line\n"))
        self.assertEqual(installed, original + b"\n" + NEW + b"\n")
        trailing = installed + BOM + b"after the block \xc3\xa9\n"
        path.write_bytes(trailing)
        self.install(path)
        self.assertEqual(path.read_bytes(), trailing)
        self.uninstall(path)
        self.assertEqual(path.read_bytes(), original + BOM + b"after the block \xc3\xa9\n")

    def test_user_edits_outside_the_block_survive_install_reinstall_and_uninstall(self):
        path = self.file(data=USER)
        self.install(path)
        text = path.read_bytes()
        edited = b"# added on top\n" + text.replace(b"Be terse.", b"Be very terse.") + b"added at the bottom\n"
        path.write_bytes(edited)
        self.install(path)  # reinstall: the block is current, so nothing changes
        self.assertEqual(path.read_bytes(), edited)
        self.uninstall(path)
        self.assertEqual(path.read_bytes(), b"# added on top\n" + USER.replace(b"Be terse.", b"Be very terse.") + b"added at the bottom\n")

    def test_running_twice_gives_identical_bytes_a_single_backup_and_no_rewrite(self):
        for rel, start in zip(FILES, (USER, USER + OLD + b"\n", USER + b"\n" + NEW + b"\n")):
            with self.subTest(start=start[-12:]):
                path = self.file(rel, start)
                self.install(path)
                first, stamp = path.read_bytes(), path.stat().st_mtime_ns
                self.install(path)
                self.assertEqual((path.read_bytes(), path.stat().st_mtime_ns), (first, stamp))
                if start != USER + b"\n" + NEW + b"\n":
                    self.assertEqual(Path(f"{path}.bak").read_bytes(), start)
                self.assertEqual([p for p in path.parent.iterdir() if p.name.endswith(".tmp")], [])

    def test_backup_is_written_once_and_never_overwritten(self):
        path = self.file(data=USER + OLD + b"\n")
        self.install(path)
        path.write_bytes(path.read_bytes().replace(b"brief --json", b"brief --json "))
        self.install(path)
        self.assertEqual(Path(f"{path}.bak").read_bytes(), USER + OLD + b"\n")

    def test_edited_old_block_is_untouched_and_gets_a_hint_on_stderr(self):
        original = USER + OLD.replace(b"opencode and agy", b"opencode and agy and more") + b"\n"
        path = self.file(data=original)
        status, out, err = self.install(path)
        self.assertEqual(path.read_bytes(), original)
        self.assertEqual((status, out), (0, ""))
        self.assertIn(str(path), err)
        self.assertIn("left untouched", err)
        self.assertFalse(Path(f"{path}.bak").exists())

    def test_broken_or_duplicated_markers_are_untouched_with_a_hint(self):
        cases = {"begin without end": BEGIN + b"\nhalf\n", "end without begin": b"x\n" + END + b"\n",
                 "end before begin": END + b"\nmid\n" + BEGIN + b"\n", "two blocks": NEW + b"\n\n" + NEW + b"\n",
                 "two begins": BEGIN + b"\n" + NEW + b"\n"}
        for name, body in cases.items():
            for action in (self.install, self.uninstall):
                with self.subTest(case=name, action=action.__name__):
                    path = self.file(data=USER + body)
                    status, out, err = action(path)
                    self.assertEqual(path.read_bytes(), USER + body)
                    self.assertEqual((status, out), (0, ""))
                    self.assertIn("left untouched", err)
                    self.assertFalse(Path(f"{path}.bak").exists())

    def test_mode_is_preserved(self):
        if sys.platform == "win32":
            self.skipTest("POSIX permission bits")
        path = self.file(data=USER)
        path.chmod(0o640)
        self.install(path)
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o640)
        self.uninstall(path)
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o640)

    def test_symlinked_file_keeps_its_link_for_install_and_uninstall(self):
        if sys.platform == "win32":
            self.skipTest("symlinks need privileges on Windows")
        real = self.file("dotfiles/CLAUDE.md", USER)
        link = self.home / ".claude" / "CLAUDE.md"
        link.parent.mkdir(parents=True)
        link.symlink_to(real)
        self.install(link)
        self.assertTrue(link.is_symlink())
        self.assertEqual(os.readlink(link), str(real))
        self.assertEqual(real.read_bytes(), USER + b"\n" + NEW + b"\n")
        self.assertEqual(Path(f"{real}.bak").read_bytes(), USER)  # next to the real file, not next to the link
        self.assertFalse(Path(f"{link}.bak").exists())
        self.uninstall(link)
        self.assertTrue(link.is_symlink())
        self.assertEqual(real.read_bytes(), USER)

    def test_write_failure_leaves_the_original_and_no_temp_file(self):
        for action, original in ((self.install, USER + OLD + b"\n"), (self.uninstall, USER + b"\n" + NEW + b"\n")):
            with self.subTest(action=action.__name__):
                path = self.file(f"{action.__name__}/f.md", original)
                with mock.patch.object(agentnote.os, "replace", side_effect=PermissionError(13, "denied", str(path))):
                    status, out, err = action(path)
                self.assertEqual(path.read_bytes(), original)
                self.assertEqual((status, out), (1, ""))
                self.assertEqual(err, f"agent note failed: {path} (PermissionError)\n")  # the type only
                self.assertEqual(sorted(p.name for p in path.parent.iterdir()), sorted([path.name, path.name + ".bak"]))

    def test_failure_while_writing_the_temp_file_leaves_the_original(self):
        path = self.file(data=USER)
        with mock.patch.object(agentnote.os, "fsync", side_effect=OSError(5, "io")):
            self.install(path)
        self.assertEqual(path.read_bytes(), USER)
        self.assertEqual([p for p in path.parent.iterdir() if p.name.endswith(".tmp")], [])

    def test_temp_file_is_created_next_to_the_target(self):
        path = self.file(data=USER)
        with mock.patch.object(agentnote.tempfile, "mkstemp", wraps=agentnote.tempfile.mkstemp) as spy:
            self.install(path)
        self.assertEqual(Path(spy.call_args.kwargs["dir"]), path.resolve().parent)


class UninstallTest(Base):
    def test_install_then_uninstall_is_byte_identical_when_the_file_ends_in_a_newline(self):
        for original in (USER, b"x\n", b"x\n\n", b"x\n\n\n", b"\n", b"a\r\nb\r\n", BOM + b"x\n", b"# only a heading\n\ny\n\n"):
            with self.subTest(original=original):
                path = self.file(data=original)
                self.install(path)
                self.assertNotEqual(path.read_bytes(), original)
                status, out, err = self.uninstall(path)
                self.assertEqual((status, err), (0, ""))
                self.assertIn(f"agent note removed: {path}", out)
                self.assertEqual(path.read_bytes(), original)
                path.with_name(path.name + ".bak").unlink()

    def test_empty_file_round_trips_and_a_missing_file_ends_up_empty(self):
        empty = self.file(FILES[0], b"")
        self.install(empty)
        self.uninstall(empty)
        self.assertEqual(empty.read_bytes(), b"")
        missing = self.file(FILES[1])
        self.install(missing)
        self.uninstall(missing)
        self.assertEqual(missing.read_bytes(), b"")  # documented: an empty file stays behind, it is not deleted

    def test_a_file_without_a_final_newline_comes_back_with_exactly_one_more(self):
        original = b"no newline at the end"
        path = self.file(data=original)
        self.install(path)
        self.uninstall(path)
        self.assertEqual(path.read_bytes(), original + b"\n")
        self.assertEqual(Path(f"{path}.bak").read_bytes(), original)  # and the backup is not restored by itself

    def test_install_uninstall_install_equals_the_first_install(self):
        for original in (USER, b"", b"no newline", b"a\r\nb\r\n"):
            with self.subTest(original=original):
                path = self.file(data=original)
                self.install(path)
                first = path.read_bytes()
                self.uninstall(path)
                self.install(path)
                self.assertEqual(path.read_bytes(), first)
                path.with_name(path.name + ".bak").unlink(missing_ok=True)

    def test_only_one_blank_line_before_the_block_is_removed(self):
        path = self.file(data=b"a\n\n\n" + NEW + b"\nb\n")
        self.uninstall(path)
        self.assertEqual(path.read_bytes(), b"a\n\nb\n")

    def test_old_block_removal_leaves_the_blank_lines_around_it(self):
        path = self.file(data=b"a\n\n" + OLD + b"\n\nb\n")
        self.uninstall(path)
        self.assertEqual(path.read_bytes(), b"a\n\n\nb\n")  # what the old installer wrote around it stays
        path = self.file(FILES[1], b"x\n\n" + OLD + b"\n")
        self.uninstall(path)
        self.assertEqual(path.read_bytes(), b"x\n\n")

    def test_no_block_means_no_write_and_no_backup(self):
        path = self.file(data=USER)
        stamp = path.stat().st_mtime_ns
        status, out, err = self.uninstall(path)
        self.assertEqual((status, out, err, path.read_bytes(), path.stat().st_mtime_ns), (0, "", "", USER, stamp))
        self.assertFalse(Path(f"{path}.bak").exists())

    def test_missing_file_is_not_created_by_uninstall(self):
        path = self.file()
        self.assertEqual(self.uninstall(path), (0, "", ""))
        self.assertFalse(path.exists())

    def test_backup_is_never_restored_automatically(self):
        path = self.file(data=USER)
        self.install(path)
        path.write_bytes(b"newer content the backup does not have\n" + path.read_bytes())
        self.uninstall(path)
        self.assertEqual(path.read_bytes(), b"newer content the backup does not have\n" + USER)
        self.assertEqual(Path(f"{path}.bak").read_bytes(), USER)


@unittest.skipIf(sys.platform == "win32", "install.sh is POSIX only")
class InstallScriptTest(Base):
    """The real script in a temp HOME, with stand-ins for systemctl and python3, so nothing outside it is touched."""

    def run_script(self, *flags, python=True, minimal=False, script=None, env_extra=None):
        """python=False leaves python3 off PATH; minimal=True leaves nothing on PATH but the stand-ins, rm and dirname."""
        bin_dir = self.home / "fakebin"
        bin_dir.mkdir(exist_ok=True)
        (bin_dir / "systemctl").write_text("#!/bin/sh\nexit 0\n")
        (bin_dir / "systemctl").chmod(0o755)
        if python and not (bin_dir / "python3").exists():
            (bin_dir / "python3").symlink_to(sys.executable)
        path = f"{bin_dir}:/usr/bin:/bin"
        if minimal:
            for tool in ("rm", "dirname"):
                if not (bin_dir / tool).exists():
                    (bin_dir / tool).symlink_to(shutil.which(tool))
            path = str(bin_dir)
        env = {"HOME": str(self.home), "PATH": path, **(env_extra or {})}
        # cwd is the temp HOME: python adds the cwd to sys.path for -c, and the repo must not be importable that way
        return subprocess.run([shutil.which("bash"), str(script or ROOT / "install.sh"), *flags], env=env, cwd=self.home,
                              capture_output=True, text=True, timeout=120)

    def test_agents_then_uninstall_on_a_temp_home(self):
        originals = {FILES[0]: USER, FILES[1]: USER + b"\n" + OLD + b"\n", FILES[2]: USER + OLD.replace(b"agy", b"agi") + b"\n"}
        for rel, data in originals.items():
            self.file(rel, data)
        (self.home / ".gemini").mkdir()  # directory exists, file does not
        first = self.run_script("--agents")
        self.assertEqual(first.returncode, 0, first.stderr)
        after = {rel: (self.home / rel).read_bytes() for rel in FILES if (self.home / rel).exists()}
        self.assertEqual(after[FILES[0]], USER + b"\n" + NEW + b"\n")
        self.assertEqual(after[FILES[1]], USER + b"\n" + NEW + b"\n")
        self.assertEqual(after[FILES[2]], originals[FILES[2]])  # edited old block: untouched
        self.assertIn("left untouched", first.stderr)
        self.assertEqual(after[FILES[3]], NEW + b"\n")
        second = self.run_script("--agents")
        self.assertEqual({rel: (self.home / rel).read_bytes() for rel in after}, after)
        self.assertEqual(second.returncode, 0, second.stderr)
        gone = self.run_script("--uninstall")
        self.assertEqual(gone.returncode, 0, gone.stderr)
        self.assertEqual((self.home / FILES[0]).read_bytes(), USER)
        self.assertEqual((self.home / FILES[1]).read_bytes(), USER)  # the old block that was migrated is gone too
        self.assertEqual((self.home / FILES[2]).read_bytes(), originals[FILES[2]])
        self.assertEqual((self.home / FILES[3]).read_bytes(), b"")
        self.assertIn("left untouched", gone.stderr)

    # --uninstall must say so when it cannot take the note out, and must not confuse that with the helper failing
    MESSAGE = "Agent note not removed; remove the harnesstat block manually.\n"

    def installed_note(self):
        original = USER
        note = self.file(FILES[0], original + b"\n" + NEW + b"\n")
        wrapper = self.home / ".local" / "bin" / "harnesstat"
        wrapper.parent.mkdir(parents=True)
        wrapper.write_text("#!/bin/sh\n")
        return note, note.read_bytes(), wrapper

    def assert_rest_of_uninstall_ran(self, result, wrapper):
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(wrapper.exists())
        self.assertIn("removed. database and config kept", result.stdout)

    def test_uninstall_without_python3_says_the_note_was_not_removed(self):
        if shutil.which("rm") is None or shutil.which("dirname") is None or shutil.which("bash") is None:
            self.skipTest("needs rm, dirname and bash")
        note, before, wrapper = self.installed_note()
        result = self.run_script("--uninstall", python=False, minimal=True)
        self.assertEqual(result.stderr, self.MESSAGE)
        self.assertEqual(note.read_bytes(), before)
        self.assert_rest_of_uninstall_ran(result, wrapper)

    def test_uninstall_where_the_module_cannot_be_imported_says_the_same(self):
        scripts, empty_src = self.home / "scripts", self.home / "empty-src"
        scripts.mkdir()
        empty_src.mkdir()
        script = scripts / "install.sh"  # a copy with no harnesstat folder beside it, and an empty SRC_DIR
        shutil.copy2(ROOT / "install.sh", script)
        note, before, wrapper = self.installed_note()
        result = self.run_script("--uninstall", script=script, env_extra={"HARNESSTAT_SRC": str(empty_src)})
        self.assertEqual(result.stderr, self.MESSAGE)
        self.assertEqual(note.read_bytes(), before)
        self.assert_rest_of_uninstall_ran(result, wrapper)

    def test_a_failing_helper_keeps_its_own_error_and_is_not_called_unavailable(self):
        inject = self.home / "inject"
        inject.mkdir()
        (inject / "sitecustomize.py").write_text(
            "import os\n\ndef denied(*args, **kwargs):\n    raise PermissionError(13, 'denied')\n\nos.replace = denied\n")
        note, before, wrapper = self.installed_note()
        result = self.run_script("--uninstall", env_extra={"PYTHONPATH": str(inject)})
        self.assertEqual(result.stderr, f"agent note failed: {note} (PermissionError)\n")
        self.assertNotIn("Agent note not removed", result.stderr)
        self.assertEqual(note.read_bytes(), before)
        self.assertEqual([p.name for p in note.parent.iterdir() if p.name.endswith(".tmp")], [])
        self.assert_rest_of_uninstall_ran(result, wrapper)

    def test_normal_uninstall_removes_the_note_and_prints_nothing_extra(self):
        note, _, wrapper = self.installed_note()
        result = self.run_script("--uninstall")
        self.assertEqual(result.stderr, "")
        self.assertEqual(note.read_bytes(), USER)
        self.assertIn(f"agent note removed: {note}", result.stdout)
        self.assert_rest_of_uninstall_ran(result, wrapper)

    def test_no_message_when_there_is_no_instruction_file_to_clean(self):
        if shutil.which("rm") is None or shutil.which("dirname") is None or shutil.which("bash") is None:
            self.skipTest("needs rm, dirname and bash")
        result = self.run_script("--uninstall", python=False, minimal=True)
        self.assertEqual((result.returncode, result.stderr), (0, ""))

    def test_directories_that_do_not_exist_are_skipped(self):
        for flags in (("--agents",), ("--uninstall",)):
            result = self.run_script(*flags)
            self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse((self.home / ".claude").exists())


if __name__ == "__main__":
    unittest.main()
