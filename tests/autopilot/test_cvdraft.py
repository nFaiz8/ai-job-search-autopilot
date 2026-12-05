import tempfile
import unittest
from pathlib import Path

from autopilot import cvdraft
from autopilot.cvdraft import cv_only_draft, pick_variant, tex_escape, write_cv_tex

TEX = "\\hypersetup{pdftitle={Alex Rivera - Resume}, pdfkeywords={Engineering Intern}}\n\\begin{document}x"


class PickVariant(unittest.TestCase):
    def test_title_rules(self):
        for title, want in [
            ("Firmware Engineering Intern", "embedded"), ("FPGA Design Intern", "embedded"),
            ("ASIC Design Verification Intern", "embedded"), ("Embedded Software Intern", "embedded"),
            ("Firmware Test Engineer Intern", "embedded"),
            ("Test Engineering Intern", "test"), ("Validation Engineer Co-op", "test"),
            ("Reliability Engineering Intern", "test"), ("Quality Engineer Intern", "test"),
            ("Manufacturing Test Intern", "test"), ("Controls Engineering Intern", "test"),
            ("Hardware Engineering Intern", "hardware"), ("Electrical Engineering Intern", "hardware"),
            ("PCB Design Intern", "hardware"), ("Power Electronics Intern", "hardware"), ("RF Intern", "hardware"),
            ("Mechanical Engineering Intern", "general"), ("Manufacturing Engineer Intern", "general"),
            ("Robotics Intern", "general"), ("Aerospace Systems Intern", "general"),
            ("Automation Engineering Co-op", "general"),
            ("Engineering Intern", "hardware"), ("", "hardware"),
        ]:
            self.assertEqual(pick_variant(title), want, title)

    def test_sector_and_summary_only_when_the_title_has_no_keyword(self):
        self.assertEqual(pick_variant("Summer Intern", "Robotics", ""), "general")
        self.assertEqual(pick_variant("Summer Intern", "", "write firmware for sensors"), "embedded")
        self.assertEqual(pick_variant("PCB Design Intern", "Robotics", "firmware"), "hardware")


class CvOnlyDraft(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        (self.root / "cv").mkdir()
        for v in cvdraft.VARIANTS:
            (self.root / "cv" / f"main_variant_{v}.tex").write_text(TEX.replace("Resume}", "Resume " + v + "}"))
        self.cmds = []

    def compile_ok(self, root, cmd, slug):
        self.cmds.append((cmd, slug))
        (root / "cv" / f"main_{slug}.pdf").write_bytes(b"%PDF-1.4")
        return 0, ""

    def test_copies_variant_and_changes_only_the_keywords(self):
        out = cv_only_draft(self.root, "acme_fw", "Firmware Intern", "CMD -I x.py", compile_fn=self.compile_ok)
        self.assertEqual(self.cmds, [("CMD -I x.py", "acme_fw")])
        self.assertEqual((out["cover_tex"], out["cover_pdf"], out["cover_text"], out["checklist_passed"],
                          out["cv_variant"], out["cv_tex"]), (None, None, "", True, "embedded", "cv/main_acme_fw.tex"))
        got = (self.root / "cv" / "main_acme_fw.tex").read_text()
        want = (self.root / "cv" / "main_variant_embedded.tex").read_text().replace(
            "pdfkeywords={Engineering Intern}", "pdfkeywords={Firmware Intern}")
        self.assertEqual(got, want)

    def test_title_is_latex_escaped(self):
        write_cv_tex(self.root, "s", "test", r"R&D Test_Eng 50% #1 \1")
        got = (self.root / "cv" / "main_s.tex").read_text()
        self.assertIn(r"pdfkeywords={R\&D Test\_Eng 50\% \#1 \textbackslash{}1}", got)
        self.assertEqual(tex_escape("a  b\n{c}"), r"a b \{c\}")

    def test_nonzero_compile_raises(self):
        with self.assertRaises(RuntimeError) as cm:
            cv_only_draft(self.root, "s", "Test Intern", "C", compile_fn=lambda r, c, s: (1, "page count"))
        self.assertIn("exited 1", str(cm.exception))

    def test_variant_without_exactly_one_keywords_value_is_refused(self):
        (self.root / "cv" / "main_variant_hardware.tex").write_text("no keywords here")
        with self.assertRaises(ValueError):
            write_cv_tex(self.root, "s", "hardware", "T")
