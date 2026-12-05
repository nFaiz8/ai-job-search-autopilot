"""compile_tex.py is the draft stage's only shell access. Hermetic: TeX and the verify tools are stubbed."""
import contextlib
import io
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from autopilot.tools import compile_tex

SLUG = "acme_ee_intern"
ACTIVE_CV = """# CV
<!-- BEGIN ACTIVE-TEMPLATE (managed by /add-template - do not edit by hand) -->
> - **Source extension:** `.tex`
> - **Compile command:** `rm -f <file>.pdf && mkdir -p build && pdflatex -interaction=nonstopmode <file>.tex`
> - **Page limit:** exactly 1 page(s)
<!-- END ACTIVE-TEMPLATE -->
stock text mentions lualatex
"""
STOCK_COVER = "## Template: Custom cover.cls (XeLaTeX)\n**Compile with:** XeLaTeX\n"


class Root:
    def __init__(self, cv_guide=ACTIVE_CV, cover_guide=STOCK_COVER):
        self.root = Path(tempfile.mkdtemp())
        skill = self.root / compile_tex.SKILL
        skill.mkdir(parents=True)
        (skill / "05-cv-templates.md").write_text(cv_guide, encoding="utf-8")
        (skill / "06-cover-letter-templates.md").write_text(cover_guide, encoding="utf-8")
        for folder, name in (("cv", f"main_{SLUG}.tex"), ("cover_letters", f"cover_{SLUG}.tex")):
            (self.root / folder).mkdir()
            (self.root / folder / name).write_text("\\documentclass{article}", encoding="utf-8")
        for day in ("2026-10-13", "2026-10-14"):
            (self.root / "autopilot" / "runs" / day / SLUG).mkdir(parents=True)


class FakeRun:
    """Stands in for subprocess.run: the 'engine' writes <stem>.pdf into -output-directory."""

    def __init__(self, engine_code=0, check_code=0, rerun_logs=0):
        self.calls, self.engine_code, self.check_code, self.rerun_logs = [], engine_code, check_code, rerun_logs

    def __call__(self, cmd, **kw):
        self.calls.append((cmd, kw))
        out = next((c.split("=", 1)[1] for c in cmd if str(c).startswith("-output-directory=")), None)
        if out is not None:
            stem = Path(cmd[-1]).stem
            log = "Rerun to get cross-references right" if self.rerun_logs > 0 else "ok"
            self.rerun_logs -= 1
            (Path(out) / f"{stem}.log").write_text(log)
            if self.engine_code == 0:
                (Path(out) / f"{stem}.pdf").write_bytes(b"%PDF-1.4")
            return mock.Mock(returncode=self.engine_code, stdout="")
        return mock.Mock(returncode=self.check_code, stdout="Verified (pages: 1)")


class CompileTex(unittest.TestCase):
    def setUp(self):
        for p in (mock.patch.object(compile_tex, "engine_path", side_effect=lambda e: f"/tinytex/{e}"),
                  mock.patch.object(compile_tex, "SANDBOX_EXEC", sys.executable)):
            p.start()
            self.addCleanup(p.stop)
        quiet = contextlib.ExitStack()
        self.out = quiet.enter_context(contextlib.redirect_stdout(io.StringIO()))
        self.err = quiet.enter_context(contextlib.redirect_stderr(io.StringIO()))
        self.addCleanup(quiet.close)

    def test_refuses_anything_but_kind_and_slug(self):
        r = Root()
        for argv in ([], ["cv"], ["cv", SLUG, "extra"], ["bib", SLUG], ["cv", "../x"], ["cv", "a/b"], ["cv", ".."],
                     ["cv", "--shell-escape"], ["cv", "missing_slug"], ["cv", "x y"]):
            run = FakeRun()
            with self.subTest(argv=argv):
                self.assertEqual(compile_tex.main(argv, root=r.root, run=run), 2)
                self.assertEqual(run.calls, [])

    def test_symlinked_source_is_refused(self):
        r = Root()
        tex = r.root / "cv" / f"main_{SLUG}.tex"
        tex.unlink()
        tex.symlink_to(r.root / "autopilot")
        run = FakeRun()
        self.assertEqual(compile_tex.main(["cv", SLUG], root=r.root, run=run), 2)
        self.assertEqual(run.calls, [])

    def test_cv_uses_active_template_engine_sandboxed_without_shell_escape(self):
        r = Root()
        run = FakeRun()
        self.assertEqual(compile_tex.main(["cv", SLUG], root=r.root, run=run), 0)
        cmd, kw = run.calls[0]
        self.assertEqual(cmd[:2], [sys.executable, "-p"])           # sandbox-exec -p <profile>
        profile = cmd[2]
        self.assertIn("(deny network*)", profile)
        self.assertIn('(deny file-read* (subpath "/Users")', profile)
        self.assertIn(f'(subpath {compile_tex._q((r.root / "cv").resolve())})', profile)
        self.assertEqual(cmd[3], "/tinytex/pdflatex")
        for flag in ("-no-shell-escape", "-interaction=nonstopmode", "-halt-on-error"):
            self.assertIn(flag, cmd)
        self.assertFalse([c for c in cmd if "shell-escape" in c and c != "-no-shell-escape"])
        self.assertEqual(cmd[-1], f"main_{SLUG}.tex")
        self.assertEqual(kw["cwd"], str(r.root / "cv"))
        self.assertEqual(kw["env"]["openin_any"], "p")
        self.assertEqual((r.root / "cv" / f"main_{SLUG}.pdf").read_bytes(), b"%PDF-1.4")
        self.assertEqual(sorted(p.name for p in (r.root / "cv").iterdir()), [f"main_{SLUG}.pdf", f"main_{SLUG}.tex"])

    def test_checks_run_with_fixed_outputs(self):
        r = Root()
        run = FakeRun()
        compile_tex.main(["cv", SLUG], root=r.root, run=run)
        verify, layout = run.calls[1][0], run.calls[2][0]
        self.assertTrue(Path(verify[1]).as_posix().endswith("tools/verify_pdf.py"))
        self.assertEqual(verify[2], f"cv/main_{SLUG}.pdf")
        self.assertEqual(verify[verify.index("--pages") + 1], "1")
        self.assertIn("--ascii-dates", verify)
        self.assertEqual(verify[verify.index("--contains") + 1], "alex.rivera@example.com")
        self.assertEqual(verify[verify.index("--dump-text") + 1], f"autopilot/runs/2026-10-14/{SLUG}/cv.txt")
        self.assertTrue(Path(layout[1]).as_posix().endswith("tools/verify_layout.py"))
        self.assertEqual(layout[2:], [f"cv/main_{SLUG}.pdf"])

    def test_cover_uses_stock_xelatex_and_one_page(self):
        r = Root()
        run = FakeRun()
        self.assertEqual(compile_tex.main(["cover", SLUG], root=r.root, run=run), 0)
        self.assertEqual(run.calls[0][0][3], "/tinytex/xelatex")
        self.assertEqual(run.calls[0][1]["cwd"], str(r.root / "cover_letters"))
        verify = run.calls[1][0]
        self.assertEqual(verify[verify.index("--pages") + 1], "1")
        self.assertNotIn("--ascii-dates", verify)

    def test_failed_check_exits_1_failed_compile_exits_2(self):
        r = Root()
        self.assertEqual(compile_tex.main(["cv", SLUG], root=r.root, run=FakeRun(check_code=1)), 1)
        self.assertEqual(compile_tex.main(["cv", SLUG], root=Root().root, run=FakeRun(engine_code=1)), 2)
        self.assertFalse((Root().root / "cv" / f"main_{SLUG}.pdf").exists())

    def _layout_case(self, tex_src, layout_out):
        r = Root()
        (r.root / "cv" / f"main_{SLUG}.tex").write_text(tex_src, encoding="utf-8")

        class LayoutFails(FakeRun):
            def __call__(self, cmd, **kw):
                res = super().__call__(cmd, **kw)
                if str(cmd[1]).endswith("verify_layout.py"):
                    return mock.Mock(returncode=1, stdout=layout_out)
                return res
        return compile_tex.main(["cv", SLUG], root=r.root, run=LayoutFails())

    FOOTER_ONLY = ("p1: text y 32..704\n\nLAYOUT PROBLEMS:\n  - p1 has body text inside the bottom margin band, "
                   "colliding with the footer; stop stretching the page\n")
    JAKE = "\\documentclass{article}\n\\pagestyle{fancy}\n\\fancyhf{}\n\\fancyfoot{}\n\\begin{document}x\\end{document}"

    def test_footer_band_ignored_only_without_a_page_footer(self):
        self.assertEqual(self._layout_case(self.JAKE, self.FOOTER_ONLY), 0)
        self.assertEqual(self._layout_case("\\pagestyle{empty}\n", self.FOOTER_ONLY), 0)
        self.assertEqual(self._layout_case("\\documentclass{article}\n", self.FOOTER_ONLY), 1)   # default page numbers
        self.assertEqual(self._layout_case(self.JAKE + "\n\\fancyfoot[C]{\\thepage}", self.FOOTER_ONLY), 1)
        self.assertEqual(self._layout_case("% \\fancyhf{} \\fancyfoot{}\n", self.FOOTER_ONLY), 1)  # commented out

    def test_other_layout_problems_still_fail(self):
        mixed = self.FOOTER_ONLY + "  - p1 has an orphaned heading at the bottom\n"
        self.assertEqual(self._layout_case(self.JAKE, mixed), 1)
        self.assertEqual(self._layout_case(self.JAKE, "LAYOUT PROBLEMS:\n  - p1 ends early\n"), 1)
        self.assertEqual(self._layout_case(self.JAKE, "garbled"), 1)

    def test_reruns_when_latex_asks(self):
        run = FakeRun(rerun_logs=1)
        compile_tex.main(["cv", SLUG], root=Root().root, run=run)
        engine_calls = [c for c, _ in run.calls if any(str(x).startswith("-output-directory=") for x in c)]
        self.assertEqual(len(engine_calls), 2)

    def test_unsupported_active_template_is_refused(self):
        typst = ACTIVE_CV.replace("pdflatex", "typst compile")
        run = FakeRun()
        self.assertEqual(compile_tex.main(["cv", SLUG], root=Root(cv_guide=typst).root, run=run), 2)
        not_tex = ACTIVE_CV.replace("`.tex`", "`.typ`")
        self.assertEqual(compile_tex.main(["cv", SLUG], root=Root(cv_guide=not_tex).root, run=run), 2)
        self.assertEqual(run.calls, [])

    def test_no_sandbox_means_no_compile(self):
        run = FakeRun()
        with mock.patch.object(compile_tex, "SANDBOX_EXEC", "/nonexistent/sandbox-exec"),                 mock.patch.object(compile_tex.shutil, "which", return_value=None):
            self.assertEqual(compile_tex.main(["cv", SLUG], root=Root().root, run=run), 2)
        self.assertEqual(run.calls, [])

    def test_real_guides_resolve(self):
        repo = Path(__file__).resolve().parents[2]
        engine, pages = compile_tex.template(repo, "05-cv-templates.md", "lualatex", 2)
        self.assertIn(engine, compile_tex.ENGINES)
        self.assertGreaterEqual(pages, 1)
        self.assertIn(compile_tex.template(repo, "06-cover-letter-templates.md", "xelatex", 1)[0], compile_tex.ENGINES)


if __name__ == "__main__":
    unittest.main()


class DockerSandbox(unittest.TestCase):
    """Hosts without sandbox-exec (Windows, Linux) run TeX in a container, or not at all."""

    def setUp(self):
        p = mock.patch.object(compile_tex, "SANDBOX_EXEC", "/nonexistent/sandbox-exec")
        p.start()
        self.addCleanup(p.stop)
        quiet = contextlib.ExitStack()
        quiet.enter_context(contextlib.redirect_stdout(io.StringIO()))
        self.err = quiet.enter_context(contextlib.redirect_stderr(io.StringIO()))
        self.addCleanup(quiet.close)

    def test_runs_the_engine_in_an_offline_container_that_sees_only_the_document_folder(self):
        r = Root()
        calls = []

        def run(cmd, **kw):
            calls.append(cmd)
            if cmd[1] == "run":
                out = next(m.split("source=", 1)[1].split(",target=/out")[0] for m in cmd if m.endswith("target=/out"))
                (Path(out) / f"main_{SLUG}.log").write_text("ok")
                (Path(out) / f"main_{SLUG}.pdf").write_bytes(b"%PDF-1.4")
            return mock.Mock(returncode=0, stdout="Verified (pages: 1)")

        with mock.patch.object(compile_tex.shutil, "which", return_value="docker"):
            self.assertEqual(compile_tex.main(["cv", SLUG], root=r.root, run=run), 0)
        cmd = calls[0]
        self.assertEqual(cmd[:2], ["docker", "run"])
        self.assertEqual(cmd[cmd.index("--network") + 1], "none")
        for flag in ("--read-only", "-no-shell-escape", "-halt-on-error"):
            self.assertIn(flag, cmd)
        binds = [m for m in cmd if m.startswith("type=bind")]
        self.assertEqual(binds[0], f"type=bind,source={(r.root / 'cv').resolve()},target=/doc,readonly")
        self.assertEqual(len(binds), 2)                     # the document folder and the private output directory
        self.assertEqual(cmd[cmd.index("-w") + 1:cmd.index("-w") + 4], ["/doc", compile_tex.TEX_IMAGE, "pdflatex"])
        self.assertEqual(cmd[-1], f"main_{SLUG}.tex")
        self.assertEqual((r.root / "cv" / f"main_{SLUG}.pdf").read_bytes(), b"%PDF-1.4")

    def test_install_ps1_pulls_the_same_image(self):
        text = (Path(compile_tex.ROOT) / "autopilot" / "install.ps1").read_text(encoding="utf-8")
        self.assertIn(f"'{compile_tex.TEX_IMAGE}'", text)
