"""
Prompt 959 (stage B4) - the NAME the engine is given for the model file.

What the real phone showed (debug-build-21): the download, the check of the fingerprint and the install notification all worked, then the engine
refused the model within seconds, every time, whatever the user closed. The cause, read in the engine's own source (LiteRT-LM v0.19.1,
`runtime/util/file_format_util.cc`): given a PATH, the engine decides the file format from the path's ending (`.litertlm`, `.task`, `.tflite`) because
by a path alone it cannot look into the file; the app stores the model as `model.bin` (the model store's registry requires exactly that name) and the
engine answers that with "Unsupported or unknown file format". The fix: the engine is given a second NAME of the very same file, `model.litertlm`
(`litertlm_runtime.engine_visible_path`): a hard link, or a symbolic link where the phone refuses a hard link.

What is pinned here: the name the engine gets, that the model file itself is never moved / copied / changed, that a stale name is replaced and a
good one reused, the two fall-backs and the honest error when neither works, that the crash guard still belongs to the real file, that the second
name goes whenever the file goes (as a hard link it would keep gigabytes alive), and - with an engine double that refuses a name it does not
recognise, the way the real one does - that the whole install reaches «ready».
Nothing here says how the REAL engine on the real phone behaves; that is exactly what the next real run shows.
"""
import errno
import hashlib
import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from model_runtime import ModelManager, NgramRuntime
from model_runtime import litertlm_runtime as LR
from model_runtime.card import parse_card
from model_runtime.runtimes import RuntimeLoadError
from tests.ownbrain_support_prompt959 import FakeBridge, OwnBrainApp, engine_runtime, tiny_choice
from tests.test_model_runtime_manager_prompt957 import MID, MODEL, PLENTY, FakeDownloader, ManagerCase, card_dict, write

ENGINE_ENDINGS = (".litertlm", ".task", ".tflite")          # what LiteRT-LM v0.19.1 recognises by the name alone
REAL_ENGINE_ANSWER = "ERR\nengine_load_failed\nFailed to create engine: Unsupported or unknown file format."
CARD = parse_card(dict(model_id="own-test", title="Test", version="1", format="litertlm", source_url="https://huggingface.co/a/b/resolve/main/m.litertlm",
                       sha256=hashlib.sha256(b"x").hexdigest(), size_bytes=10, license="apache-2.0"))


class StrictEngine(FakeBridge):
    """The real engine's rule for a path: only a name it recognises is a model; anything else is "Unsupported or unknown file format"."""

    def load(self, path, tokens):
        self.loads.append((path, tokens))
        if not str(path).endswith(ENGINE_ENDINGS):
            self.loaded = False
            return REAL_ENGINE_ANSWER
        self.loaded = True
        return "OK\nloaded"


class Folder(unittest.TestCase):
    """A temporary folder with a `model.bin` in it."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = self._tmp.name
        self.model = os.path.join(self.dir, "model.bin")
        with open(self.model, "wb") as handle:
            handle.write(b"the model bytes" * 100)
        self.alias = os.path.join(self.dir, LR.ENGINE_FILE_NAME)

    def fingerprint(self, path):
        info = os.stat(path)
        with open(path, "rb") as handle:
            return (info.st_ino, info.st_size, info.st_mtime_ns, hashlib.sha256(handle.read()).hexdigest())


class EngineVisiblePathTests(Folder):
    def test_the_name_the_engine_gets_is_one_it_recognises(self):
        self.assertEqual(LR.ENGINE_FILE_NAME, "model.litertlm")
        self.assertIn(LR.ENGINE_SUFFIX, ENGINE_ENDINGS)
        given = LR.engine_visible_path(self.model)
        self.assertEqual(given, self.alias)
        self.assertTrue(given.endswith(ENGINE_ENDINGS))
        self.assertEqual(os.path.dirname(given), os.path.dirname(self.model), "the same folder: the engine writes its caches next to the file it is given")

    def test_it_is_the_very_same_file_a_hard_link_with_no_second_copy(self):
        before = self.fingerprint(self.model)
        given = LR.engine_visible_path(self.model)
        self.assertTrue(os.path.samefile(given, self.model))
        self.assertFalse(os.path.islink(given))
        self.assertEqual(os.stat(self.model).st_nlink, 2, "two names, one file: no second copy of the gigabytes")
        self.assertEqual(self.fingerprint(self.model), before, "the model file itself is not moved, copied or changed")
        self.assertEqual(self.fingerprint(given), before)

    def test_a_path_that_already_ends_in_the_engines_suffix_is_returned_as_it_is(self):
        own = os.path.join(self.dir, "brain.litertlm")
        with open(own, "wb") as handle:
            handle.write(b"x")
        self.assertEqual(LR.engine_visible_path(own), own)
        self.assertEqual(sorted(os.listdir(self.dir)), ["brain.litertlm", "model.bin"], "nothing is created for a name that already works")

    def test_a_good_name_that_is_already_there_is_reused_not_made_again(self):
        first = LR.engine_visible_path(self.model)
        inode = os.stat(first).st_ino
        with mock.patch("os.link", side_effect=AssertionError("must not link again")), mock.patch("os.unlink", side_effect=AssertionError("must not unlink")):
            self.assertEqual(LR.engine_visible_path(self.model), first)
        self.assertEqual(os.stat(first).st_ino, inode)

    def test_a_name_left_by_a_file_that_was_replaced_is_made_again(self):
        LR.engine_visible_path(self.model)
        replacement = os.path.join(self.dir, "new.part")                     # the model was downloaded again: a new file now stands at model.bin
        with open(replacement, "wb") as handle:
            handle.write(b"another model" * 50)
        os.replace(replacement, self.model)
        self.assertFalse(os.path.samefile(self.alias, self.model), "the old name still leads to the OLD bytes")
        given = LR.engine_visible_path(self.model)
        self.assertTrue(os.path.samefile(given, self.model))
        with open(given, "rb") as handle:
            self.assertEqual(handle.read(), b"another model" * 50)

    def test_a_foreign_file_or_a_dangling_link_under_the_name_is_replaced(self):
        with open(self.alias, "wb") as handle:
            handle.write(b"somebody else's file")
        self.assertEqual(LR.engine_visible_path(self.model), self.alias)
        self.assertTrue(os.path.samefile(self.alias, self.model))
        os.unlink(self.alias)
        os.symlink("does-not-exist.bin", self.alias)
        self.assertEqual(LR.engine_visible_path(self.model), self.alias)
        self.assertTrue(os.path.samefile(self.alias, self.model))
        self.assertFalse(os.path.islink(self.alias))

    def test_a_folder_under_the_name_is_an_error_and_is_left_alone(self):
        os.mkdir(self.alias)
        with self.assertRaises(RuntimeLoadError) as caught:
            LR.engine_visible_path(self.model)
        self.assertEqual((caught.exception.code, caught.exception.detail), ("engine_alias_failed", "EISDIR"))
        self.assertTrue(os.path.isdir(self.alias))
        self.assertEqual(self.fingerprint(self.model)[1], len(b"the model bytes" * 100))

    def test_where_a_hard_link_is_refused_a_symbolic_link_does_the_same_job(self):
        before = self.fingerprint(self.model)
        for number in (errno.EPERM, errno.EACCES, errno.EXDEV, errno.ENOTSUP, errno.ENOSPC):
            with self.subTest(errno=errno.errorcode[number]):
                if os.path.lexists(self.alias):
                    os.unlink(self.alias)
                with mock.patch("os.link", side_effect=OSError(number, "refused")):
                    given = LR.engine_visible_path(self.model)
                self.assertEqual(given, self.alias)
                self.assertTrue(os.path.islink(given))
                self.assertEqual(os.readlink(given), "model.bin", "relative: the link and the file are in the same folder")
                self.assertTrue(os.path.samefile(given, self.model))
                self.assertEqual(self.fingerprint(self.model), before)

    def test_when_neither_kind_of_link_can_be_made_the_error_names_what_the_phone_said(self):
        for number, name in ((errno.EPERM, "EPERM"), (errno.EACCES, "EACCES"), (errno.ENOSPC, "ENOSPC")):
            with self.subTest(errno=name):
                with mock.patch("os.link", side_effect=OSError(number, "no")), mock.patch("os.symlink", side_effect=OSError(number, "no")):
                    with self.assertRaises(RuntimeLoadError) as caught:
                        LR.engine_visible_path(self.model)
                self.assertEqual((caught.exception.code, caught.exception.detail), ("engine_alias_failed", name))
                self.assertFalse(os.path.lexists(self.alias), "no half-made name is left behind")
        with mock.patch("os.link", side_effect=OSError(0, "no")), mock.patch("os.symlink", side_effect=OSError(0, "no")):
            with self.assertRaises(RuntimeLoadError) as caught:
                LR.engine_visible_path(self.model)
        self.assertEqual(caught.exception.detail, "OSError", "an error without a number is still named, never an exception of another kind")

    def test_a_python_build_without_the_link_calls_is_handled_like_a_refusal(self):
        with mock.patch("os.link", side_effect=AttributeError("no link here")):
            given = LR.engine_visible_path(self.model)
        self.assertTrue(os.path.islink(given), "no hard link offered: the symbolic link does the job")
        os.unlink(given)
        with mock.patch("os.link", side_effect=AttributeError("no link")), mock.patch("os.symlink", side_effect=NotImplementedError("no symlink")):
            with self.assertRaises(RuntimeLoadError) as caught:
                LR.engine_visible_path(self.model)
        self.assertEqual((caught.exception.code, caught.exception.detail), ("engine_alias_failed", "NotImplementedError"),
                         "named by its type when it has no error number; never an exception of another kind")

    def test_a_stale_name_that_cannot_be_removed_is_an_error_not_an_exception(self):
        with open(self.alias, "wb") as handle:
            handle.write(b"stale")
        with mock.patch("os.unlink", side_effect=PermissionError(errno.EACCES, "no")):
            with self.assertRaises(RuntimeLoadError) as caught:
                LR.engine_visible_path(self.model)
        self.assertEqual((caught.exception.code, caught.exception.detail), ("engine_alias_failed", "EACCES"))

    def test_it_is_exported(self):
        for name in ("engine_visible_path", "ENGINE_SUFFIX", "ENGINE_FILE_NAME"):
            self.assertIn(name, LR.__all__)


class LoadTests(Folder):
    def runtime(self, bridge):
        return engine_runtime(bridge)

    def test_the_engine_is_given_the_second_name_and_the_context_size(self):
        bridge = StrictEngine()
        loaded = self.runtime(bridge).load(self.model, CARD)
        self.assertEqual(bridge.loads, [(self.alias, LR.ENGINE_CONTEXT_TOKENS)])
        self.assertTrue(bridge.loads[0][0].endswith(ENGINE_ENDINGS))
        self.assertEqual((loaded.path, loaded.handle.path), (self.model, self.model), "what the app keeps - and the crash guard - is the REAL file")

    def test_the_old_behaviour_is_what_the_real_engine_refused(self):
        """The double refuses `model.bin` exactly as the engine did on the phone - which is why a pass-through (the bug) fails this module."""
        self.assertEqual(StrictEngine().load(self.model, 2048), REAL_ENGINE_ANSWER)
        self.assertEqual(StrictEngine().load(self.alias, 2048), "OK\nloaded")

    def test_the_crash_guard_still_belongs_to_the_real_file(self):
        bridge = StrictEngine()
        seen = {}
        original = bridge.load

        def load(path, tokens):
            seen["marker_before_load"] = os.path.exists(self.model + LR.MARKER_SUFFIX)
            seen["alias_marker"] = os.path.exists(self.alias + LR.MARKER_SUFFIX)
            return original(path, tokens)

        bridge.load = load
        self.runtime(bridge).load(self.model, CARD)
        self.assertEqual(seen, {"marker_before_load": True, "alias_marker": False})
        self.assertTrue(LR.crash_guard_active(self.model))
        self.assertTrue(LR.reset_crash_guard(self.model))
        self.assertFalse(LR.crash_guard_active(self.model))

    def test_an_engine_refusal_lifts_the_guard_and_keeps_the_engines_own_words(self):
        bridge = StrictEngine()
        bridge.load = lambda path, tokens: REAL_ENGINE_ANSWER
        with self.assertRaises(RuntimeLoadError) as caught:
            self.runtime(bridge).load(self.model, CARD)
        self.assertEqual(caught.exception.code, "engine_load_failed")
        self.assertEqual(caught.exception.detail, "Failed to create engine: Unsupported or unknown file format.")
        self.assertFalse(LR.crash_guard_active(self.model), "the engine answered, so the process survived")

    def test_the_engines_words_are_kept_up_to_a_hundred_and_sixty_characters(self):
        for words, kept in (("w" * 150, 150), ("w" * 400, 160)):
            bridge = FakeBridge(load_result="ERR\nengine_load_failed\n" + words)
            with self.assertRaises(RuntimeLoadError) as caught:
                self.runtime(bridge).load(self.model, CARD)
            self.assertEqual(len(caught.exception.detail), kept)
            LR.reset_crash_guard(self.model)

    def test_a_name_that_cannot_be_made_stops_before_the_guard_and_before_the_engine(self):
        bridge = StrictEngine()
        with mock.patch("os.link", side_effect=OSError(errno.EPERM, "no")), mock.patch("os.symlink", side_effect=OSError(errno.EPERM, "no")):
            with self.assertRaises(RuntimeLoadError) as caught:
                self.runtime(bridge).load(self.model, CARD)
        self.assertEqual((caught.exception.code, caught.exception.detail), ("engine_alias_failed", "EPERM"))
        self.assertEqual(bridge.loads, [], "the engine is not called with a name it would refuse")
        self.assertFalse(os.path.lexists(self.model + LR.MARKER_SUFFIX), "nothing was loaded, so there is no unfinished load to guard")

    def test_an_unfinished_earlier_load_is_refused_before_any_name_is_made(self):
        with open(self.model + LR.MARKER_SUFFIX, "w", encoding="ascii") as handle:
            handle.write("loading since 1\n")
        bridge = StrictEngine()
        with self.assertRaises(RuntimeLoadError) as caught:
            self.runtime(bridge).load(self.model, CARD)
        self.assertEqual(caught.exception.code, "crashed_before")
        self.assertFalse(os.path.lexists(self.alias))
        self.assertEqual(bridge.loads, [])

    def test_a_second_load_reuses_the_name(self):
        bridge = StrictEngine()
        runtime = self.runtime(bridge)
        runtime.load(self.model, CARD)
        LR.reset_crash_guard(self.model)
        inode = os.stat(self.alias).st_ino
        runtime.load(self.model, CARD)
        self.assertEqual(os.stat(self.alias).st_ino, inode)
        self.assertEqual([path for path, _ in bridge.loads], [self.alias, self.alias])

    def test_a_model_file_that_is_a_link_or_missing_is_still_refused_first(self):
        os.unlink(self.model)
        with self.assertRaises(RuntimeLoadError) as caught:
            self.runtime(StrictEngine()).load(self.model, CARD)
        self.assertEqual(caught.exception.code, "model_file_invalid")
        self.assertFalse(os.path.lexists(self.alias))

    def test_a_model_that_already_has_the_engines_suffix_gets_no_second_name(self):
        own = os.path.join(self.dir, "brain.litertlm")
        os.replace(self.model, own)
        bridge = StrictEngine()
        self.runtime(bridge).load(own, CARD)
        self.assertEqual(bridge.loads[0][0], own)
        self.assertFalse(os.path.lexists(self.alias))

    def test_the_first_question_failure_keeps_the_engines_words_too(self):
        bridge = StrictEngine(chat_error="engine_generate_failed\n" + "g" * 150)
        runtime = self.runtime(bridge)
        loaded = runtime.load(self.model, CARD)
        report = runtime.smoke_test(loaded)
        self.assertFalse(report.ok)
        self.assertEqual(report.details, "engine_generate_failed:" + "g" * 150)


class TheSecondNameGoesWithTheFile(ManagerCase):
    """As a hard link the second name would keep the whole file on the disk after the file is "deleted": every way the file leaves takes it too."""

    def make(self):
        manager = self.manager()
        self.assertTrue(manager.register(card_dict()).ok)
        directory = os.path.join(self.root, "files", MID, "1.0")
        self.model = os.path.join(directory, "model.bin")
        self.alias = os.path.join(directory, LR.ENGINE_FILE_NAME)
        return manager

    def with_alias(self, data=MODEL):
        write(self.model, data)
        os.link(self.model, self.alias)
        self.assertEqual(os.stat(self.model).st_nlink, 2)

    def test_a_discarded_file_takes_the_second_name_with_it(self):
        manager = self.make()
        self.with_alias()
        manager._discard_file(self.model)
        self.assertEqual([os.path.lexists(self.model), os.path.lexists(self.alias)], [False, False])

    def test_a_file_quarantined_after_a_failed_check_takes_the_second_name_with_it(self):
        manager = self.make()
        self.with_alias()
        card = parse_card(card_dict())
        manager._quarantine(card, self.model)
        self.assertFalse(os.path.lexists(self.alias))
        self.assertFalse(os.path.lexists(self.model))
        kept = [os.path.join(manager._store.rejected_dir, name) for name in os.listdir(manager._store.rejected_dir)]
        self.assertEqual(len(kept), 1)
        self.assertEqual(os.stat(kept[0]).st_nlink, 1, "the rejected file is held once, not twice")

    def test_a_removed_model_leaves_no_folder_and_no_second_name(self):
        manager = self.make()
        self.with_alias()
        manager._ensure()[MID]["state"] = "registered"
        self.assertTrue(manager.remove(MID).ok)
        self.assertFalse(os.path.lexists(self.alias))
        self.assertFalse(os.path.exists(os.path.dirname(self.model)))

    def test_a_file_that_is_missing_at_start_up_takes_a_lingering_second_name_too(self):
        manager = self.make()
        self.with_alias()
        manager._ensure()[MID]["state"] = "downloaded"
        os.unlink(self.model)
        report = manager.recover()
        self.assertEqual(report["missing_files"], [MID])
        self.assertFalse(os.path.lexists(self.alias), "the lingering name would hold the whole file while the app says the file is missing")

    def test_a_new_file_taking_the_place_of_the_old_one_drops_the_old_second_name(self):
        manager = self.make()
        self.with_alias(b"the old model bytes")
        manager._ensure()[MID]["state"] = "registered"
        source = os.path.join(self.root, "incoming.bin")
        write(source, MODEL)
        self.assertTrue(manager.adopt_file(MID, source).ok)
        self.assertFalse(os.path.lexists(self.alias))
        self.assertEqual(os.stat(self.model).st_nlink, 1)

    def test_an_imported_copy_taking_the_place_of_the_old_file_drops_the_old_second_name(self):
        manager = self.make()
        self.with_alias(b"the old model bytes")
        manager._ensure()[MID]["state"] = "registered"
        source = os.path.join(self._tmp.name, "picked.bin")
        write(source, MODEL)
        self.assertTrue(manager.import_local_file(MID, source).ok)
        self.assertFalse(os.path.lexists(self.alias))

    def test_a_second_name_that_is_not_there_is_nothing_to_fail_over(self):
        manager = self.make()
        write(self.model, MODEL)
        manager._discard_file(self.model)                                   # no second name: no error
        self.assertFalse(os.path.lexists(self.model))


class EverythingInstallsWithAStrictEngine(OwnBrainApp):
    """The whole way to a ready brain through the real chat, with an engine double that refuses a name it does not recognise (the real engine's rule)."""

    def setUp(self):
        super().setUp()
        self.bridge = StrictEngine(answers=self.answers)
        self.start_app()

    def model_dir(self, key="light"):
        return os.path.join(self.hub.root, "models", "files", tiny_choice(key).model_id, "1")

    def test_the_install_reaches_ready_and_the_engine_got_the_second_name(self):
        self.install_light()
        self.assertEqual(self.ob.status()["phase"], "ready")
        folder = self.model_dir()
        self.assertEqual(len(self.bridge.loads), 1)
        path = self.bridge.loads[0][0]
        self.assertEqual(path, os.path.join(folder, "model.litertlm"))
        self.assertTrue(os.path.samefile(path, os.path.join(folder, "model.bin")))
        self.assertEqual(os.stat(os.path.join(folder, "model.bin")).st_nlink, 2)
        self.assertEqual(self.model_status("light").file["rel"].rsplit("/", 1)[1], "model.bin", "the store's own name is unchanged")

    def test_a_retry_after_a_failed_load_reuses_the_name_and_downloads_nothing(self):
        real = self.bridge.load
        self.bridge.load = lambda path, tokens: (self.bridge.loads.append((path, tokens)) or "ERR\nengine_load_failed\nFailed to create engine: out of memory")
        self.ask("مغز خودت را بگیر")
        self.ask("سبک")
        self.ask("بله")
        self.assertEqual((self.ob.status()["phase"], self.ob.status()["code"]), ("failed", "engine_load_failed"))
        folder = self.model_dir()
        inode = os.stat(os.path.join(folder, "model.litertlm")).st_ino
        requests = len(self.cdn.requests)
        self.bridge.load = real
        self.assertIn("آماده است", self.ask("مغز را دوباره امتحان کن"))
        self.assertEqual(os.stat(os.path.join(folder, "model.litertlm")).st_ino, inode, "the same name, reused")
        self.assertEqual(len(self.cdn.requests), requests, "a retry after a failed load must not download again")

    def test_deleting_the_brain_frees_both_names(self):
        self.install_light()
        folder = self.model_dir()
        self.assertTrue(os.path.lexists(os.path.join(folder, "model.litertlm")))
        self.reset_brain()
        self.assertFalse(os.path.exists(folder), "no folder, no model.bin and no second name is left")

    def test_a_phone_that_refuses_every_link_says_so_instead_of_blaming_the_ram(self):
        with mock.patch("os.link", side_effect=OSError(errno.EPERM, "no")), mock.patch("os.symlink", side_effect=OSError(errno.EPERM, "no")):
            self.ask("مغز خودت را بگیر")
            self.ask("سبک")
            self.ask("بله")
        state = self.ob.status()
        self.assertEqual((state["phase"], state["code"]), ("failed", "engine_alias_failed"))
        self.assertEqual(self.bridge.loads, [])
        text = self.ask("وضعیت مغز")
        self.assertIn("engine_alias_failed", text)
        self.assertIn("EPERM", text)
        self.assertIn("سازندهٔ برنامه", text)
        self.assertNotIn("آماده است", text)
        self.assertNotIn("اغلب حافظهٔ رم", text)
        self.assertIn("وضعیت مغز", self.ask("یه سوال عجیب و غریب درباره فلان"))          # a free sentence points at the status, which has the words
        self.assertTrue(os.path.isfile(os.path.join(self.model_dir(), "model.bin")), "the healthy file is kept for the next try")


class OldBehaviourIsNotKeptForNgram(ManagerCase):
    """The other engines do not need a second name: the n-gram model keeps being loaded from `model.bin`, and no second name is made for it."""

    def test_an_ngram_model_never_gets_a_second_name(self):
        manager = self.usable()
        directory = os.path.dirname(manager.model_path(MID))
        self.assertEqual(sorted(os.listdir(directory)), ["model.bin"])


if __name__ == "__main__":
    unittest.main()
