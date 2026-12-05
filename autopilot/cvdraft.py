"""The default draft: no LLM call, no cover letter (candidate's rule 2026-11-16).

Since the 2026-11-15 rule the CV is never tailored: one of four fixed variants is copied and only the \\hypersetup
pdfkeywords value becomes the job title. A cover letter is written only when a form requires one (pipeline)."""
import re
import subprocess
from pathlib import Path

VARIANTS = ("embedded", "test", "hardware", "general")
DEFAULT_VARIANT = "hardware"
# Checked in this order, first hit wins (so "Firmware Test Engineer" is embedded, "Mechanical Test" is test).
_RULES = (
    ("embedded", r"firmware|embedded|\bfpga\b|\basic\b|\brtl\b|\bverilog\b|systemverilog|\bvhdl\b|digital (design|logic)"
                 r"|soc design|design verification|\bdv\b|microcontroller|\bmcu\b|bare[- ]metal|\brtos\b"),
    ("test", r"\btest(s|ing)?\b|validation|reliability|\bqa\b|quality|controls?\b|verification|\bv&v\b|metrology"
             r"|calibration|\bate\b|failure analysis"),
    ("hardware", r"electrical|hardware|\bpcb\b|\bboard\b|power|analog|\brf\b|circuit|electronics?|\bee\b|antenna"
                 r"|signal integrity|battery|\bsemiconductor|\bwireless|\bpower electronics"),
    ("general", r"mechanical|manufactur|\bsystems?\b|robot|aerospace|aeronautic|automation|industrial|process"
                r"|mechatronic|product|materials?|thermal|structural|civil|propulsion|\bcad\b|design engineer|operations"),
)


def pick_variant(title: str, sector: str = "", summary: str = "") -> str:
    """Variant by the job title; the evaluation's sector/summary only break a title with no keyword at all."""
    for text in (title or "", f"{sector} {summary}"):
        low = text.lower()
        for name, rx in _RULES:
            if re.search(rx, low):
                return name
    return DEFAULT_VARIANT


_TEX_ESCAPES = {"\\": r"\textbackslash{}", "&": r"\&", "%": r"\%", "$": r"\$", "#": r"\#", "_": r"\_",
                "{": r"\{", "}": r"\}", "~": r"\textasciitilde{}", "^": r"\textasciicircum{}"}


def tex_escape(text: str) -> str:
    return "".join(_TEX_ESCAPES.get(c, c) for c in " ".join(str(text).split()))


_KEYWORDS = re.compile(r"pdfkeywords=\{[^{}]*\}")


def write_cv_tex(root: Path, slug: str, variant: str, title: str) -> Path:
    src = Path(root) / "cv" / f"main_variant_{variant}.tex"
    text = src.read_text(encoding="utf-8")
    if len(_KEYWORDS.findall(text)) != 1:
        raise ValueError(f"{src.name}: expected exactly one pdfkeywords value")
    out = Path(root) / "cv" / f"main_{slug}.tex"
    if out.is_symlink():
        out.unlink()
    # a function replacement: the escaped title must not be read as regex group references
    out.write_text(_KEYWORDS.sub(lambda m: "pdfkeywords={" + tex_escape(title) + "}", text), encoding="utf-8")
    return out


def run_compile(root: Path, compile_cmd: str, slug: str, timeout: int = 400) -> tuple:
    """(exit code, output tail) of `<compile_cmd> cv <slug>` from the repo root."""
    proc = subprocess.run([*compile_cmd.split(), "cv", slug], cwd=root, capture_output=True, text=True,
                          timeout=timeout)
    return proc.returncode, (proc.stdout + proc.stderr)[-500:]


def cv_only_draft(root: Path, slug: str, title: str, compile_cmd: str, sector: str = "", summary: str = "",
                  compile_fn=None) -> dict:
    """Write cv/main_<slug>.tex from the picked variant and compile it. Returns the draft dict (no cover letter);
    the pipeline stages the PDF into submit/<slug>/. Raises RuntimeError when the compile does not exit 0."""
    variant = pick_variant(title, sector, summary)
    write_cv_tex(root, slug, variant, title)
    code, tail = (compile_fn or run_compile)(Path(root), compile_cmd, slug)
    if code != 0:
        raise RuntimeError(f"CV compile exited {code}: {tail.strip()[-300:]}")
    return {"cv_tex": f"cv/main_{slug}.tex", "cover_tex": None, "cover_pdf": None, "cover_text": "",
            "checklist_passed": True, "checklist_failures": [], "cv_variant": variant}
