import json
import os
import signal
import time
import shlex
import sys
import tempfile
import unittest
from pathlib import Path

from datetime import date
from string import Template

from autopilot.claude_stage import (COMPILE_CMD, DENY_TOOLS, READ_SCOPED, StageError, _build_cmd, answer_tools,
                                    check_answers, check_draft, compiled_pdfs, check_draft_stage, check_evaluation, draft_tools,
                                    evaluate_tools, run_stage)
from tests.autopilot.helpers import make_root

FAKE = Path(__file__).resolve().parent / "fake_claude.py"
DAY, SLUG = date(2026, 10, 14), "acme_ee_intern"
ANSWER_TOOLS = answer_tools(DAY, SLUG)
EVALUATE_TOOLS = evaluate_tools(DAY, SLUG)
DRAFT_TOOLS = draft_tools(DAY, SLUG)
REPO = Path(__file__).resolve().parents[2]
PDF = b"%PDF-1.4 test"
EMAIL_TEXT = lambda path: "Alex Rivera alex.rivera@example.com"


class RunStage(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.s = make_root(self.tmp)
        self.s.claude_bin = f"{shlex.quote(sys.executable)} {shlex.quote(str(FAKE))}"
        prompts = self.s.autopilot / "prompts"
        prompts.mkdir(parents=True)
        (prompts / "t.md").write_text("Job $company\nWrite your result as JSON to: $output_path\n")
        self.out = self.tmp / "out.json"

    def run_with(self, mode, payload='{"ok": true}', validate=lambda d: [], timeout=5):
        os.environ["FAKE_CLAUDE_MODE"] = mode
        os.environ["FAKE_CLAUDE_PAYLOAD"] = payload
        try:
            return run_stage(self.s, "t", {"company": "Atoms"}, ["Read"], self.out, timeout, validate)
        finally:
            os.environ.pop("FAKE_CLAUDE_MODE")
            os.environ.pop("FAKE_CLAUDE_PAYLOAD")

    def test_ok(self):
        self.assertEqual(self.run_with("ok"), {"ok": True})
        log = json.loads(Path(str(self.out) + ".claude.json").read_text())
        self.assertEqual(log["allowed"], ["Read"])

    def test_model_and_effort_are_pinned_per_stage(self):
        self.run_with("ok")
        log = json.loads(Path(str(self.out) + ".claude.json").read_text())
        self.assertEqual((log["model"], log["effort"]), ("opus", "medium"))   # unknown stage -> default
        prompts = self.s.autopilot / "prompts"
        for name, model, effort in (("evaluate", "sonnet", "medium"), ("answer", "opus", "medium"), ("draft", "opus", "high")):
            (prompts / f"{name}.md").write_text("Write your result as JSON to: $output_path\n")
            os.environ["FAKE_CLAUDE_MODE"] = "ok"
            try:
                run_stage(self.s, name, {}, ["Read"], self.out, 5, lambda d: [])
            finally:
                os.environ.pop("FAKE_CLAUDE_MODE")
            log = json.loads(Path(str(self.out) + ".claude.json").read_text())
            self.assertEqual((log["model"], log["effort"]), (model, effort), name)

    def test_failures_raise(self):
        for mode in ("fail", "nofile", "badjson"):
            with self.subTest(mode=mode), self.assertRaises(StageError):
                self.out.unlink(missing_ok=True)
                self.run_with(mode)

    def test_timeout_raises(self):
        with self.assertRaises(StageError):
            self.run_with("sleep", timeout=1)

    def test_exit_reports_the_json_error_not_the_stderr_warning(self):
        with self.assertRaisesRegex(StageError, "Can't reach the API server"):
            self.run_with("apierror")

    def test_is_error_raises(self):
        with self.assertRaises(StageError):
            self.run_with("iserror")

    def test_crashing_validator_raises_stage_error(self):
        with self.assertRaises(StageError):
            self.run_with("ok", validate=lambda d: d["missing"])

    def test_stale_output_removed(self):
        self.out.write_text('{"stale": true}')
        with self.assertRaises(StageError):
            self.run_with("nofile")

    def test_non_object_json_raises(self):
        with self.assertRaises(StageError):
            self.run_with("ok", payload="[1, 2]")

    def test_timeout_kills_grandchild(self):
        pidfile = self.tmp / "gc.pid"
        os.environ["FAKE_CLAUDE_PIDFILE"] = str(pidfile)
        try:
            with self.assertRaises(StageError):
                self.run_with("grandchild", timeout=2)
        finally:
            os.environ.pop("FAKE_CLAUDE_PIDFILE")
        gc = int(pidfile.read_text())
        for _ in range(20):
            try:
                os.kill(gc, 0)
            except ProcessLookupError:
                break
            time.sleep(0.1)
        with self.assertRaises(ProcessLookupError):
            os.kill(gc, 0)

    def test_setup_failures_raise_stage_error(self):
        os.environ["FAKE_CLAUDE_MODE"] = "ok"
        try:
            with self.assertRaises(StageError) as cm:  # missing template variable
                run_stage(self.s, "t", {}, ["Read"], self.out, 5, lambda d: [])
            self.assertIsInstance(cm.exception.__cause__, KeyError)
            with self.assertRaises(StageError) as cm:  # missing template file
                run_stage(self.s, "nope", {"company": "x"}, ["Read"], self.out, 5, lambda d: [])
            self.assertIsInstance(cm.exception.__cause__, FileNotFoundError)
            (self.s.autopilot / "prompts" / "bad.md").write_bytes(b"\xff\xfe$company\n")
            with self.assertRaises(StageError) as cm:  # undecodable template
                run_stage(self.s, "bad", {"company": "x"}, ["Read"], self.out, 5, lambda d: [])
            self.assertIsInstance(cm.exception.__cause__, UnicodeDecodeError)
            self.s.claude_bin = "/nonexistent/claude-bin"
            with self.assertRaises(StageError) as cm:  # missing binary
                run_stage(self.s, "t", {"company": "x"}, ["Read"], self.out, 5, lambda d: [])
            self.assertIsInstance(cm.exception.__cause__, FileNotFoundError)
        finally:
            os.environ.pop("FAKE_CLAUDE_MODE")

    def test_output_parent_dir_created(self):
        self.out = self.tmp / "deep" / "er" / "out.json"
        self.assertEqual(self.run_with("ok"), {"ok": True})

    def test_undecodable_output_raises(self):
        with self.assertRaises(StageError) as cm:
            self.run_with("badutf8")
        self.assertIsInstance(cm.exception.__cause__, UnicodeDecodeError)

    def test_validation_errors_raise(self):
        with self.assertRaises(StageError) as cm:
            self.run_with("ok", validate=lambda d: ["score missing"])
        self.assertIn("score missing", str(cm.exception))


class ProjectDenies(unittest.TestCase):
    def test_every_shell_allow_in_the_real_project_settings_is_denied(self):
        from autopilot.claude_stage import project_denies
        allow = json.loads((REPO / ".claude/settings.json").read_text())["permissions"]["allow"]
        denies = project_denies(REPO)
        for rule in allow:
            if rule.startswith(("Bash", "WebFetch", "mcp__")):
                self.assertIn(rule, denies)
        self.assertIn("Bash(python3 tools/verify_pdf.py:*)", denies)
        self.assertNotIn("Skill(job-application-assistant)", denies)
        cmd = _build_cmd("claude", "P", draft_tools("2026-10-14", SLUG), denies)
        dis = cmd[cmd.index("--disallowedTools") + 1:cmd.index("--allowedTools")]
        self.assertIn("Bash(pdftotext:*)", dis)
        self.assertIn(f"Bash({COMPILE_CMD}:*)", cmd[cmd.index("--allowedTools") + 1:])
        self.assertNotIn(f"Bash({COMPILE_CMD}:*)", dis)

    def test_local_settings_and_malformed_files(self):
        from autopilot.claude_stage import project_denies
        root = Path(tempfile.mkdtemp())
        (root / ".claude").mkdir()
        self.assertEqual(project_denies(root), [])
        (root / ".claude/settings.local.json").write_text(json.dumps(
            {"permissions": {"allow": ["Bash(rm:*)", "Read(/x)", "mcp__gmail__send", 5]}}))
        self.assertEqual(project_denies(root), ["Bash(rm:*)", "mcp__gmail__send"])
        (root / ".claude/settings.json").write_text("{not json")
        with self.assertRaises(StageError):
            project_denies(root)

    def test_run_stage_applies_project_denies(self):
        root = Path(tempfile.mkdtemp())
        s = make_root(root)
        (root / ".claude").mkdir(exist_ok=True)
        (root / ".claude/settings.json").write_text("{broken")
        prompts = s.autopilot / "prompts"
        prompts.mkdir(parents=True, exist_ok=True)
        (prompts / "t.md").write_text("x $output_path")
        with self.assertRaises(StageError):
            run_stage(s, "t", {}, ["Read"], root / "o.json", 5, lambda d: [])


class BuildCmd(unittest.TestCase):
    def test_answer_stage_is_locked_down(self):
        cmd = _build_cmd("claude", "PROMPT", ANSWER_TOOLS)
        i = cmd.index("--tools")
        self.assertEqual(cmd[i + 1:i + 3], ["Read", "Write"])
        self.assertEqual(cmd[i + 3], "--strict-mcp-config")
        self.assertNotIn("--mcp-config", cmd)
        self.assertEqual(cmd[cmd.index("--allowedTools") + 1:],
                         [*ANSWER_TOOLS, f"Edit(/autopilot/runs/2026-10-14/{SLUG}/**)"])
        self.assertEqual(cmd[cmd.index("--disallowedTools") + 1:cmd.index("--allowedTools")], DENY_TOOLS)
        for private in ("diplomas", "references", "linkedin", ".browser-profile", "gmail"):
            self.assertTrue([d for d in DENY_TOOLS if private in d], private)
        self.assertNotIn("Read", cmd[cmd.index("--allowedTools") + 1:])
        for banned in ("Bash", "WebFetch", "WebSearch"):
            self.assertFalse([c for c in cmd if banned in c], banned)

    def test_base_names_deduplicated_in_order(self):
        cmd = _build_cmd("claude", "P", DRAFT_TOOLS)
        names = cmd[cmd.index("--tools") + 1:cmd.index("--strict-mcp-config")]
        self.assertEqual(names, list(dict.fromkeys(names)))
        self.assertEqual(names, ["Read", "Write", "Edit", "Agent", "WebSearch", "WebFetch", "Skill", "Bash"])
        self.assertNotIn("Glob", names)
        self.assertNotIn("Grep", names)


class DraftLockdown(unittest.TestCase):
    """C2: the unattended draft stage reads untrusted posting text, so every grant is scoped."""

    def test_no_bare_or_wide_grants(self):
        for banned in ("Read", "Glob", "Grep", "Edit", "Write", "Bash", "Bash(cp:*)", "Bash(cd:*)", "Bash(rm -f:*)",
                       "Bash(rm -rf build:*)", "Bash(mv build/:*)", "Bash(pdflatex:*)", "Bash(xelatex:*)",
                       "Bash(lualatex:*)", "Bash(mkdir -p submit/:*)", "Bash(mkdir -p build:*)"):
            self.assertNotIn(banned, DRAFT_TOOLS, banned)
        bash = [t for t in DRAFT_TOOLS if t.startswith("Bash")]
        self.assertEqual(bash, [f"Bash({COMPILE_CMD}:*)"])
        for keep in ("Agent", "WebSearch", "WebFetch", "Skill(job-application-assistant)"):
            self.assertIn(keep, DRAFT_TOOLS)

    def test_writes_and_edits_are_this_job_only(self):
        writes = sorted(t for t in DRAFT_TOOLS if t.startswith(("Write(", "Edit(")))
        want = [f"{v}({p})" for v in ("Edit", "Write") for p in sorted(
            [f"/autopilot/runs/2026-10-14/{SLUG}/**", f"/cover_letters/cover_{SLUG}.tex", f"/cv/main_{SLUG}.tex"])]
        self.assertEqual(writes, sorted(want))

    def test_reads_stay_inside_the_repo(self):
        reads = [t for t in DRAFT_TOOLS if t.startswith("Read")]
        for r in reads:
            self.assertRegex(r, r"^Read\(/[^~]")
            self.assertNotIn("..", r)
        self.assertTrue(set(READ_SCOPED) <= set(reads))
        self.assertIn("Read(/.claude/commands/**)", reads)

    def test_scope_rejects_odd_slugs_and_days(self):
        for day, slug in ((DAY, "../x"), (DAY, "a/b"), (DAY, "*"), (DAY, ""), ("2026-1-1", "x"), (DAY, "..")):
            with self.subTest(day=day, slug=slug), self.assertRaises(ValueError):
                draft_tools(day, slug)
        with self.assertRaises(ValueError):
            answer_tools(DAY, "a/../../b")

    def test_per_job_write_scope_for_every_stage(self):
        for tools in (EVALUATE_TOOLS, ANSWER_TOOLS):
            self.assertEqual([t for t in tools if t.startswith("Write")],
                             [f"Write(/autopilot/runs/2026-10-14/{SLUG}/**)"])
        self.assertNotEqual(answer_tools(DAY, "other_job"), ANSWER_TOOLS)

    def test_evaluate_has_no_glob_or_grep(self):
        self.assertNotIn("Glob", EVALUATE_TOOLS)
        self.assertNotIn("Grep", EVALUATE_TOOLS)

    def test_draft_prompt_uses_exactly_the_allowed_compile_command(self):
        text = (REPO / "autopilot" / "prompts" / "draft.md").read_text(encoding="utf-8")
        rendered = Template(text).substitute(company="A", title="T", url="u", slug=SLUG, compile=COMPILE_CMD,
                                             posting_path="p", evaluation_path="e", output_path="o")
        self.assertIn(f"{COMPILE_CMD} cv {SLUG}", rendered)
        self.assertIn(f"{COMPILE_CMD} cover {SLUG}", rendered)
        for gone in ("submit/" + SLUG + "/Alex", "cp ", "\"cv_pdf\""):
            self.assertNotIn(gone, rendered.replace("no cp, mv", ""))
        self.assertTrue((REPO / COMPILE_CMD.split()[-1]).is_file())
        self.assertIn(" -I ", COMPILE_CMD)


class Validators(unittest.TestCase):
    def test_check_evaluation(self):
        good = {"key": "k", "score": 70, "veto": "pass", "eligible": True, "gpa_flag": False,
                "deadline": None, "caps_found": []}
        self.assertEqual(check_evaluation(good), [])
        self.assertEqual(check_evaluation({**good, "deadline": "2027-01-01"}), [])
        self.assertTrue(check_evaluation({**good, "score": True}))
        self.assertTrue(check_evaluation({k: v for k, v in good.items() if k != "eligible"}))
        self.assertTrue(check_evaluation({**good, "gpa_flag": "no"}))
        self.assertTrue(check_evaluation({**good, "deadline": 5}))
        self.assertTrue(check_evaluation({**good, "caps_found": ["x"]}))
        self.assertFalse(check_evaluation({**good, "caps_found": [{"max": 2}, {"max": 1, "scope": "role"},
                                                                  {"max": 3, "scope": "company"}]}))
        self.assertTrue(check_evaluation({**good, "caps_found": [{"max": 2, "scope": "everyone"}]}))
        self.assertEqual(check_evaluation(good, expected_key="k"), [])
        self.assertTrue(check_evaluation(good, expected_key="other"))
        self.assertTrue(check_evaluation({**good, "score": "70/100"}))
        self.assertTrue(check_evaluation({**good, "veto": "maybe"}))
        self.assertTrue(check_evaluation({**good, "score": 140}))

    def test_check_answers(self):
        self.assertEqual(check_answers({"values": {"a": "b"}, "unknown": []}), [])
        self.assertTrue(check_answers({"values": [], "unknown": []}))
        self.assertTrue(check_answers({"values": {}, "unknown": "a"}))
        self.assertEqual(check_answers({"values": {"a": True, "b": ["x"]}, "unknown": ["c"]}), [])
        self.assertTrue(check_answers({"values": {"a": 5}, "unknown": []}))
        self.assertTrue(check_answers({"values": {"a": [1]}, "unknown": []}))
        self.assertTrue(check_answers({"values": {}, "unknown": [1]}))
        self.assertTrue(check_answers({"values": {"a": "b"}, "unknown": ["a"]}))

    def test_tool_lists_have_no_bare_read_for_untrusted_stages(self):
        for tools in (ANSWER_TOOLS, EVALUATE_TOOLS):
            self.assertNotIn("Read", tools)


class CheckDraft(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        d = self.root / "submit" / "acme"
        d.mkdir(parents=True)
        (d / "cv.pdf").write_bytes(PDF)
        (d / "cover.pdf").write_bytes(PDF)
        (self.root / "other.pdf").write_bytes(PDF)
        self.good = {"cv_pdf": "submit/acme/cv.pdf", "cover_pdf": "submit/acme/cover.pdf",
                     "cover_text": "Dear team", "checklist_passed": True}

    def test_good(self):
        self.assertEqual(check_draft(self.root, pdf_text=EMAIL_TEXT)(self.good), [])
        self.assertEqual(check_draft(self.root, "acme", EMAIL_TEXT)(self.good), [])

    def test_upload_must_be_a_pdf_carrying_the_application_email(self):
        c = check_draft(self.root, "acme", EMAIL_TEXT)
        (self.root / "submit/acme/cv.pdf").write_bytes(b"%PDX-1.4 not a pdf")
        self.assertTrue(any("not a PDF" in p for p in c(self.good)))
        (self.root / "submit/acme/cv.pdf").write_bytes(PDF)
        self.assertTrue(any("does not contain alex.rivera@example.com" in p
                            for p in check_draft(self.root, "acme", lambda p: "someone@else.com")(self.good)))

        def unavailable(path):
            raise RuntimeError("pdftotext not found")
        self.assertTrue(any("unreadable" in p for p in check_draft(self.root, "acme", unavailable)(self.good)))
        (self.root / "submit/acme/cv.pdf").unlink()
        (self.root / "submit/acme/cv.pdf").symlink_to(self.root / "other.pdf")
        self.assertTrue(check_draft(self.root, "acme", EMAIL_TEXT)(self.good))

    def test_missing_pdftotext_fails_closed(self):
        from unittest import mock
        from autopilot import pdfcheck
        with mock.patch.object(pdfcheck, "pdftotext_path", return_value=None):
            probs = check_draft(self.root, "acme")(self.good)
        self.assertTrue(any("pdftotext not found" in p for p in probs), probs)

    def test_bad(self):
        c = check_draft(self.root, "acme", EMAIL_TEXT)
        self.assertTrue(c({**self.good, "checklist_passed": "true"}))
        self.assertTrue(c({**self.good, "checklist_passed": False}))
        self.assertTrue(c({**self.good, "cover_text": "  "}))
        self.assertTrue(c({**self.good, "cover_text": None}))
        self.assertTrue(c({**self.good, "cv_pdf": "other.pdf"}))
        self.assertTrue(c({**self.good, "cv_pdf": str(self.root / "submit/acme/cv.pdf")}))
        self.assertTrue(c({**self.good, "cv_pdf": "submit/acme/../../other.pdf"}))
        self.assertTrue(c({**self.good, "cv_pdf": "submit/acme/missing.pdf"}))
        self.assertTrue(c({**self.good, "cv_pdf": None}))
        self.assertTrue(c({**self.good, "cover_pdf": None}))
        self.assertTrue(check_draft(self.root, "zzz", EMAIL_TEXT)(self.good))

    def test_cv_only_draft_is_valid(self):
        c = check_draft(self.root, "acme", EMAIL_TEXT)
        cv_only = {"cv_pdf": "submit/acme/cv.pdf", "cover_pdf": None, "cover_text": "", "checklist_passed": True}
        self.assertEqual(c(cv_only), [])
        self.assertEqual(c({"cv_pdf": "submit/acme/cv.pdf", "checklist_passed": True}), [])   # keys absent
        self.assertEqual(compiled_pdfs("acme", cover=False), {"cv_pdf": "cv/main_acme.pdf"})

    def test_cv_only_draft_still_needs_a_good_cv_and_no_stray_cover_text(self):
        c = check_draft(self.root, "acme", EMAIL_TEXT)
        cv_only = {"cv_pdf": "submit/acme/cv.pdf", "cover_pdf": None, "cover_text": "", "checklist_passed": True}
        self.assertTrue(c({**cv_only, "cv_pdf": "submit/acme/missing.pdf"}))
        self.assertTrue(c({**cv_only, "checklist_passed": False}))
        self.assertTrue(c({**cv_only, "cover_text": "Dear team"}))
        self.assertTrue(c({"cover_pdf": None, "checklist_passed": True}))     # cv_pdf missing


class CheckDraftStage(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        (self.root / "cv").mkdir()
        (self.root / "cover_letters").mkdir()
        (self.root / "cv" / f"main_{SLUG}.pdf").write_bytes(PDF)
        (self.root / "cover_letters" / f"cover_{SLUG}.pdf").write_bytes(PDF)
        self.good = {"cv_tex": f"cv/main_{SLUG}.tex", "cover_tex": f"cover_letters/cover_{SLUG}.tex",
                     "cover_text": "Dear team", "checklist_passed": False}

    def test_good_even_with_failed_checklist(self):
        self.assertEqual(check_draft_stage(self.root, SLUG)(self.good), [])

    def test_bad(self):
        c = check_draft_stage(self.root, SLUG)
        self.assertTrue(c({**self.good, "cv_tex": "cv/main_other.tex"}))
        self.assertTrue(c({**self.good, "cover_text": ""}))
        self.assertTrue(c({k: v for k, v in self.good.items() if k != "cover_tex"}))
        (self.root / "cv" / f"main_{SLUG}.pdf").write_bytes(b"not a pdf")
        self.assertTrue(any("compiled PDF" in p for p in c(self.good)))
        (self.root / "cv" / f"main_{SLUG}.pdf").unlink()
        self.assertTrue(any("compiled PDF" in p for p in c(self.good)))
