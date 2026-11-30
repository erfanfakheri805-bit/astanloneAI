"""
Prompt 959 (stage B4) - the engine's OWN words about a failure reach the user.

What the real phone showed (debug-build-21): every failed load said «engine_load_failed ... اغلب حافظهٔ رم کم آمده؛ برنامه‌های دیگر را ببند». The
engine's real message (here: the file format was not recognised) was thrown away on the way (`ModelManager.load` kept only the code), and the advice
about the RAM was a guess that was wrong - the user closed every app and nothing changed. Now:

* the model manager passes the engine's words on (`StageReport.detail`, `ModelManager.failure_detail`), as ONE plain line of at most 160 characters;
* the own brain keeps them in its failure's detail as `<stage>: <words>` (the state file refuses control characters and anything over 200 characters -
  and then saves NOTHING - so the words are cleaned first), and they survive a restart;
* the chat text shows them on a line of their own, and says «close the other apps» ONLY when the engine's words are about memory;
* the self-test report and the manual import's report carry them too.

Nothing here says how the real engine words its errors; the double answers with the strings the Java bridge sends.
"""
import json
import os
import sys
import unittest
from unittest import mock

sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from brain_hub import ownbrain_state as ST
from brain_hub import selftest as S
from model_runtime import ModelManager, ModelStatus, NgramRuntime, PipelineReport, StageReport
from model_runtime.runtimes import RuntimeAvailability, RuntimeLoadError, SmokeReport
from persian_brain import hub_messages_llm as LLM
from persian_brain import hub_messages_ownbrain as BM
from tests.ownbrain_support_prompt959 import OwnBrainApp
from tests.test_model_runtime_manager_prompt957 import MID, NO_LLAMA, ManagerCase

WISH = "مغز خودت را بگیر"
UNKNOWN_FORMAT = "Failed to create engine: Unsupported or unknown file format."


class WordsRuntime(NgramRuntime):
    """The n-gram runtime with a load / first question that fail the way the test says (`load_error`: a RuntimeLoadError or an exception)."""

    load_error = None
    smoke = None
    unavailable = False

    def availability(self):
        if self.unavailable:
            return RuntimeAvailability(False, "dependency_missing", "engine missing", "engine missing")
        return super().availability()

    def load(self, path, card):
        if self.load_error is not None:
            raise self.load_error
        return super().load(path, card)

    def smoke_test(self, loaded):
        if isinstance(self.smoke, Exception):
            raise self.smoke
        return self.smoke if self.smoke is not None else super().smoke_test(loaded)


class ManagerWordsTests(ManagerCase):
    def prepared(self, runtime):
        manager = self.manager(runtimes=[runtime, NO_LLAMA()])
        self.assertTrue(manager.register(__import__("tests.test_model_runtime_manager_prompt957", fromlist=["card_dict"]).card_dict()).ok)
        self.assertTrue(manager.download(MID, approved=True).ok)
        return manager

    def test_a_stage_report_still_takes_three_values_and_has_no_words_by_default(self):
        report = StageReport("verify", True, "ok")
        self.assertEqual((report.stage, report.ok, report.code, report.detail), ("verify", True, "ok", ""))

    def test_the_status_of_a_model_has_no_new_field(self):
        names = set(ModelStatus.__dataclass_fields__)
        self.assertEqual(names, {"model_id", "state", "ok", "code", "stage", "reasons", "usable", "message_fa", "message_en", "card", "file", "runtime",
                                 "license_ack", "license_policy"}, "the words travel beside the status, not inside what the app shows and stores")

    def test_a_failed_load_passes_the_engines_words_on(self):
        runtime = WordsRuntime()
        runtime.load_error = RuntimeLoadError("engine_load_failed", UNKNOWN_FORMAT)
        manager = self.prepared(runtime)
        report = manager.prepare(MID)
        self.assertFalse(report.ok)
        self.assertEqual([(s.stage, s.ok, s.code) for s in report.stages], [("verify", True, "ok"), ("compatibility", True, "ok"),
                                                                           ("load", False, "engine_load_failed")])
        self.assertEqual([s.detail for s in report.stages], ["", "", UNKNOWN_FORMAT])
        self.assertEqual(manager.failure_detail(MID), UNKNOWN_FORMAT)
        self.assertEqual(report.status.code, "engine_load_failed")

    def test_the_words_are_one_plain_line_of_at_most_160_characters(self):
        runtime = WordsRuntime()
        runtime.load_error = RuntimeLoadError("engine_load_failed", "first line\nsecond\tline\x00\x07 \x7f  " + "w" * 400)
        manager = self.prepared(runtime)
        said = manager.prepare(MID).stages[-1].detail
        self.assertLessEqual(len(said), 160)
        self.assertTrue(said.startswith("first line second line w"))
        self.assertFalse([c for c in said if ord(c) < 32 or ord(c) == 127], "no control character")
        self.assertNotIn("  ", said)

    def test_an_exception_of_another_kind_is_named_not_quoted(self):
        runtime = WordsRuntime()
        runtime.load_error = ValueError("secret details of some library")
        manager = self.prepared(runtime)
        report = manager.prepare(MID)
        self.assertEqual((report.stages[-1].code, report.stages[-1].detail), ("engine_load_failed", "ValueError"))

    def test_a_first_question_that_fails_passes_its_words_on(self):
        runtime = WordsRuntime()
        runtime.smoke = SmokeReport(False, "engine_generate_failed:boom", "")
        manager = self.prepared(runtime)
        report = manager.prepare(MID)
        self.assertEqual([(s.stage, s.ok, s.code, s.detail) for s in report.stages][-1], ("smoke", False, "smoke_failed", "engine_generate_failed:boom"))
        runtime.smoke = RuntimeError("anything")
        self.assertTrue(manager.reopen(MID).ok, "the own brain's retry opens a failed model again before it prepares it")
        report = manager.prepare(MID)
        self.assertEqual([(s.stage, s.code, s.detail) for s in report.stages][-1], ("smoke", "smoke_failed", "RuntimeError"))

    def test_a_stage_that_passes_clears_the_words_and_a_later_failure_does_not_borrow_them(self):
        runtime = WordsRuntime()
        runtime.load_error = RuntimeLoadError("engine_load_failed", UNKNOWN_FORMAT)
        manager = self.prepared(runtime)
        manager.prepare(MID)
        self.assertEqual(manager.failure_detail(MID), UNKNOWN_FORMAT)
        runtime.load_error = None
        self.assertTrue(manager.reopen(MID).ok)
        report = manager.prepare(MID)
        self.assertTrue(report.ok, report)
        self.assertEqual(manager.failure_detail(MID), "")
        self.assertEqual({s.detail for s in report.stages}, {""})
        runtime.load_error = RuntimeLoadError("engine_load_failed", "again")
        manager.unload(MID, wait=True)
        manager._ensure()[MID]["state"] = "verified"
        with open(manager.model_path(MID), "ab") as handle:                           # the file changes under the app: the CHECK fails, not the load
            handle.write(b"x")
        report = manager.prepare(MID)
        self.assertEqual((report.stages[-1].stage, report.stages[-1].detail), ("verify", ""), "a verify failure carries no words of an earlier load")

    def test_a_stage_that_fails_without_the_engine_does_not_borrow_the_words_of_an_earlier_load(self):
        runtime = WordsRuntime()
        runtime.load_error = RuntimeLoadError("engine_load_failed", UNKNOWN_FORMAT)
        manager = self.prepared(runtime)
        manager.prepare(MID)
        self.assertEqual(manager.failure_detail(MID), UNKNOWN_FORMAT)
        runtime.load_error, runtime.unavailable = None, True             # the engine is now missing: the COMPATIBILITY stage refuses (not via the failure path)
        self.assertTrue(manager.reopen(MID).ok)
        report = manager.prepare(MID)
        self.assertEqual([(s.stage, s.ok, s.code, s.detail) for s in report.stages][-1], ("compatibility", False, "dependency_missing", ""))

    def test_a_load_that_works_clears_the_words_even_when_no_pipeline_runs_it(self):
        runtime = WordsRuntime()
        runtime.load_error = RuntimeLoadError("engine_load_failed", UNKNOWN_FORMAT)
        manager = self.prepared(runtime)
        manager.prepare(MID)
        runtime.load_error = None
        self.assertTrue(manager.reopen(MID).ok)
        self.assertTrue(manager.verify(MID).ok)
        self.assertTrue(manager.check_compatibility(MID).ok)
        self.assertTrue(manager.load(MID).ok)
        self.assertEqual(manager.failure_detail(MID), "")

    def test_a_first_question_that_works_clears_the_words_even_when_no_pipeline_runs_it(self):
        runtime = WordsRuntime()
        runtime.smoke = SmokeReport(False, "engine_generate_failed:boom", "")
        manager = self.prepared(runtime)
        manager.prepare(MID)
        self.assertEqual(manager.failure_detail(MID), "engine_generate_failed:boom")
        runtime.smoke = None
        self.assertTrue(manager.reopen(MID).ok)
        for step in (manager.verify, manager.check_compatibility, manager.load, manager.smoke_test):
            self.assertTrue(step(MID).ok)
        self.assertEqual(manager.failure_detail(MID), "")

    def test_removing_the_model_forgets_the_words(self):
        runtime = WordsRuntime()
        runtime.load_error = RuntimeLoadError("engine_load_failed", UNKNOWN_FORMAT)
        manager = self.prepared(runtime)
        manager.prepare(MID)
        self.assertTrue(manager.remove(MID).ok)
        self.assertEqual(manager.failure_detail(MID), "")
        self.assertEqual(manager.failure_detail("never-heard-of-it"), "")


class OwnBrainWordsTests(OwnBrainApp):
    def go(self, load="ERR\nengine_load_failed\n" + UNKNOWN_FORMAT, **bridge):
        self.bridge.load_result = load
        for name, value in bridge.items():
            setattr(self.bridge, name, value)
        self.ask(WISH)
        self.ask("سبک")
        return self.ask("بله")

    def state_file(self):
        with open(os.path.join(self.own_dir, ST.STATE_FILE), encoding="utf-8") as handle:
            return json.load(handle)

    def test_the_engines_words_are_in_the_failure_and_in_the_chat(self):
        self.go()
        state = self.ob.status()
        self.assertEqual((state["phase"], state["code"]), ("failed", "engine_load_failed"))
        self.assertEqual(state["detail"], "load: " + UNKNOWN_FORMAT)
        text = self.ask("وضعیت مغز")
        self.assertIn(UNKNOWN_FORMAT, text)
        self.assertIn("engine_load_failed", text)
        self.assertIn(BM.RETRY, text)
        self.assertNotIn("آماده است", text)

    def test_the_old_blanket_advice_about_the_ram_is_gone_when_the_engine_said_something_else(self):
        self.go()
        text = self.ask("وضعیت مغز")
        self.assertNotIn("اغلب", text)
        self.assertIn("موتور از کمبودِ رم حرفی نزد", text)
        self.assertNotIn("برنامه‌های دیگر را ببند", text)
        self.assertIn("سازندهٔ برنامه", text)
        self.assertIn("دانلودِ دوباره لازم نیست", text)

    def test_the_advice_about_the_ram_comes_when_the_engine_itself_spoke_of_memory(self):
        self.go(load="ERR\nengine_load_failed\nstd::bad_alloc")
        text = self.ask("وضعیت مغز")
        self.assertIn("std::bad_alloc", text)
        self.assertIn("حافظهٔ رم کم آمده", text)
        self.assertIn("برنامه‌های دیگر را ببند", text)
        self.assertIn(BM.DELETE, text)

    def test_without_words_it_does_not_pretend_to_know_the_cause(self):
        self.go(load="ERR\nengine_load_failed\n")
        state = self.ob.status()
        self.assertEqual(state["detail"], "load")
        text = self.ask("وضعیت مغز")
        self.assertIn("موتور دلیلش را نگفت", text)
        self.assertNotIn("اغلب", text)
        self.assertNotIn("موتور خودش گفت", text)

    def test_the_words_survive_a_restart(self):
        self.go()
        self.assertEqual(self.state_file()["detail"], "load: " + UNKNOWN_FORMAT)
        self.start_app()
        state = self.ob.status()
        self.assertEqual((state["phase"], state["code"], state["detail"]), ("failed", "engine_load_failed", "load: " + UNKNOWN_FORMAT))
        self.assertIn(UNKNOWN_FORMAT, self.ask("وضعیت مغز"))

    def test_hostile_words_are_cleaned_so_that_the_state_is_still_saved_and_read_back(self):
        hostile = "line one\nline two\ttab\x07bell\x00nul  sep " + "x" * 400
        self.go(load="ERR\nengine_load_failed\n" + hostile)
        state = self.ob.status()
        self.assertEqual((state["phase"], state["code"]), ("failed", "engine_load_failed"))
        self.assertLessEqual(len(state["detail"]), 200)
        self.assertFalse([c for c in state["detail"] if ord(c) < 32 or ord(c) == 127])
        self.assertTrue(state["detail"].startswith("load: line one line two tab"))
        saved = self.state_file()
        self.assertEqual(saved["detail"], state["detail"], "the state file accepted it (a refused state is not saved at all)")
        self.start_app()
        self.assertEqual((self.ob.status()["phase"], self.ob.status()["detail"]), ("failed", state["detail"]), "and it is read back, not set aside as damaged")

    def test_the_longest_words_still_fit_the_state_file(self):
        self.go(load="ERR\nengine_load_failed\n" + "ی" * 400)
        saved = self.state_file()
        self.assertLessEqual(len(saved["detail"]), 200)
        self.assertEqual(saved["code"], "engine_load_failed")

    def test_the_failure_keeps_to_the_state_files_limit_whatever_its_detail(self):
        self.ob._fail("engine_load_failed", "d" * 500)
        self.assertEqual(len(self.ob.status()["detail"]), 200)
        self.assertEqual(len(self.state_file()["detail"]), 200, "the state file took it (a text over 200 characters is refused and then nothing is saved)")

    def test_the_own_brain_cleans_the_words_itself_whoever_passed_them_on(self):
        said = self.ob._stage_detail(StageReport("load", False, "engine_load_failed", "a\x07b\n c\t\x00 " + "w" * 400))
        self.assertTrue(said.startswith("load: a b c w"))
        self.assertLessEqual(len(said), 200)
        self.assertFalse([c for c in said if ord(c) < 32 or ord(c) == 127])
        self.assertEqual(self.ob._stage_detail(StageReport("load", False, "x")), "load")
        self.assertEqual(self.ob._stage_detail(None), "")
        self.assertEqual(self.ob._stage_detail(StageReport("s" * 50, False, "x", "words")), "s" * 24 + ": words")

    def test_a_first_question_that_fails_shows_the_engines_words_too(self):
        self.go(load="OK\nloaded", chat_error="engine_generate_failed")
        state = self.ob.status()
        self.assertEqual((state["phase"], state["code"]), ("failed", "smoke_failed"))
        self.assertEqual(state["detail"], "smoke: engine_generate_failed")
        text = self.ask("وضعیت مغز")
        self.assertIn("جوابِ درستی نداد", text)
        self.assertIn("engine_generate_failed", text)
        self.assertIn("موتور گفت", text)
        self.assertIn(BM.RETRY, text)

    def test_a_retry_that_works_leaves_no_words_behind(self):
        self.go()
        self.bridge.load_result = "OK\nloaded"
        self.assertIn("آماده است", self.ask(BM.RETRY))
        state = self.ob.status()
        self.assertEqual((state["phase"], state["code"], state["detail"]), ("ready", "", ""))

    def test_a_failure_of_another_kind_keeps_its_old_detail(self):
        self.cdn.files["light"] = bytes(b ^ 1 for b in self.cdn.files["light"])
        self.ask(WISH)
        self.ask("سبک")
        self.ask("بله")
        state = self.ob.status()
        self.assertEqual(state["code"], "hash_mismatch")
        self.assertNotIn(": ", state["detail"].split(" ")[0], "a download's detail is not turned into <stage>: <words>")


class TextTests(unittest.TestCase):
    MEMORY = ("out of memory", "Out Of Memory while mapping", "java.lang.OutOfMemoryError", "OOM", "oom killer", "ENOMEM", "std::bad_alloc",
              "Cannot allocate memory", "not enough memory", "insufficient memory for the model")
    NOT_MEMORY = (UNKNOWN_FORMAT, "AllocateTensors failed", "no room for the file", "boom", "zoom factor", "Unsupported model: gemma", "INVALID_ARGUMENT")

    def test_the_ram_advice_is_given_for_memory_words_and_only_for_them(self):
        for words in self.MEMORY:
            text = BM.failure_text("engine_load_failed", "load: " + words)
            self.assertIn("حافظهٔ رم کم آمده", text, words)
            self.assertIn("برنامه‌های دیگر را ببند", text, words)
        for words in self.NOT_MEMORY:
            text = BM.failure_text("engine_load_failed", "load: " + words)
            self.assertNotIn("حافظهٔ رم کم آمده", text, words)
            self.assertNotIn("برنامه‌های دیگر را ببند", text, words)
            self.assertIn("موتور از کمبودِ رم حرفی نزد", text, words)

    def test_the_words_stand_on_a_line_of_their_own_and_are_isolated_from_the_persian(self):
        text = BM.failure_text("engine_load_failed", "load: " + UNKNOWN_FORMAT)
        lines = text.split("\n")
        self.assertEqual(len(lines), 3)
        self.assertEqual(lines[1], "موتور خودش گفت: ⁦" + UNKNOWN_FORMAT + "⁩")

    def test_every_sentence_the_text_tells_the_user_to_say_is_a_known_one(self):
        known = {BM.RETRY, BM.DELETE}
        for code, detail in (("engine_load_failed", "load: " + UNKNOWN_FORMAT), ("engine_load_failed", "load: out of memory"), ("engine_load_failed", "load"),
                             ("engine_alias_failed", "load: EPERM"), ("smoke_failed", "smoke: engine_generate_failed:x"), ("zzz", "load: words")):
            import re
            said = set(re.findall(r"«([^»]+)»", BM.failure_text(code, detail)))
            self.assertLessEqual(said, known | {"آماده", "zzz"}, (code, detail, said))

    def test_a_detail_that_is_only_a_stage_or_a_downloads_own_detail_is_not_taken_for_words(self):
        self.assertEqual(BM._stage_and_words("load"), ("load", ""))
        self.assertEqual(BM._stage_and_words("smoke"), ("smoke", ""))
        self.assertEqual(BM._stage_and_words("load: a b: c"), ("load", "a b: c"))
        self.assertEqual(BM._stage_and_words("private ip=198.18.0.5"), ("private ip=198.18.0.5", ""))
        self.assertEqual(BM._stage_and_words("write failed: disk"), ("write failed: disk", ""), "only a known stage may stand before the colon")
        self.assertEqual(BM._stage_and_words(None), ("", ""))
        self.assertEqual(BM._stage_and_words(""), ("", ""))

    def test_the_older_detail_that_is_only_the_stage_still_gives_the_stage_in_the_generic_text(self):
        text = BM.failure_text("zzz_unknown", "load")
        self.assertIn("بارگذاریِ مغز در حافظه", text)
        self.assertNotIn("موتور گفت", text)
        self.assertIn("مرحلهٔ", BM.failure_text("zzz_unknown", "verify: words"))
        self.assertIn("words", BM.failure_text("zzz_unknown", "verify: words"))

    def test_the_failed_first_question_is_recognised_by_its_stage_with_or_without_words(self):
        for detail in ("smoke", "smoke: engine_generate_failed"):
            self.assertIn("جوابِ درستی نداد", BM.failure_text("anything_else", detail))

    def test_the_alias_failure_is_not_blamed_on_the_ram_or_the_file(self):
        text = BM.failure_text("engine_alias_failed", "load: EACCES")
        self.assertIn("نه رم و نه فایل", text)
        self.assertIn("EACCES", text)
        self.assertIn("گوشی گفت", text)
        self.assertNotIn("موتور خودش گفت", text)
        self.assertIn("دانلودِ دوباره لازم نیست", text)

    def test_the_other_engine_codes_get_the_same_honest_text(self):
        for code in ("engine_load_failed", "model_file_invalid", "model_file_unreadable", "not_loaded", "engine_error", "engine_out_of_memory"):
            text = BM.failure_text(code, "load: " + UNKNOWN_FORMAT)
            self.assertIn(UNKNOWN_FORMAT, text, code)
            self.assertIn("(کد: %s)" % code, text)


class OtherReportsTests(unittest.TestCase):
    def test_the_manual_imports_report_shows_the_engines_words_for_the_failed_stage(self):
        status = ModelStatus("m", "failed", False, "engine_load_failed", "load", ("engine_load_failed",), False, "x", "y")
        report = PipelineReport("m", False, (StageReport("verify", True, "ok"), StageReport("load", False, "engine_load_failed", UNKNOWN_FORMAT)), status)
        text = LLM.import_done("m", "مدل", report)
        self.assertIn("engine_load_failed", text)
        self.assertIn(UNKNOWN_FORMAT, text)
        old = PipelineReport("m", False, (StageReport("verify", True, "ok"), StageReport("load", False, "engine_load_failed")), status)
        self.assertIn("ناموفق", LLM.import_done("m", "مدل", old))

    def test_the_self_test_report_keeps_the_whole_failure_detail_and_names_no_path(self):
        class Brain:
            def status(self):
                return {"phase": "failed", "sub": "", "choice": "light", "percent": 100, "bytes": 5, "total": 5, "code": "engine_load_failed",
                        "detail": "load: Failed to create engine at /data/user/0/com.erfan.standaloneai/files/m/model.litertlm: " + "e" * 150,
                        "resumable": False, "consent": True}

        out = S._ownbrain(Brain())
        self.assertTrue(out["detail"].startswith("load: Failed to create engine at <path>"))
        self.assertGreater(len(out["detail"]), 120, "the generic cut of 120 would lose the end of the engine's words")
        self.assertLessEqual(len(out["detail"]), 200)
        self.assertNotIn("/data/", out["detail"])
        self.assertEqual(set(out), {"phase", "sub", "choice", "percent", "bytes", "total", "code", "detail", "resumable", "consent", "known"})

    def test_a_detail_that_is_missing_stays_an_empty_text(self):
        class Brain:
            def status(self):
                return {"phase": "idle", "code": "", "detail": None}

        self.assertEqual(S._ownbrain(Brain())["detail"], "")


if __name__ == "__main__":
    unittest.main()
