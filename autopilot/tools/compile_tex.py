r"""Compile one autopilot draft document. The draft stage's ONLY shell access.

  autopilot/.venv/bin/python autopilot/tools/compile_tex.py cv <slug>      # cv/main_<slug>.tex
  autopilot/.venv/bin/python autopilot/tools/compile_tex.py cover <slug>   # cover_letters/cover_<slug>.tex

Exactly two arguments. The engine and page limit come from the active template (the ACTIVE-TEMPLATE block in
05-cv-templates.md / 06-cover-letter-templates.md), falling back to the stock lualatex (CV) / xelatex (cover letter).
The engine always runs with -no-shell-escape and -halt-on-error, in the document's own folder, inside a sandbox. On
macOS that is sandbox-exec, which allows no network and no file reads under /Users, /Volumes or the temp trees except
TinyTeX, that one folder and a private output directory. Elsewhere (Windows, Linux) it is a TeX Live container with no
network that sees only that folder (read-only), the output directory and a TeX cache volume. (TeX's \input reads any path - kpathsea's openin_any does
not stop it - and the PDF is uploaded to a third party, so the sandbox is what keeps other files out of it.)
Only <name>.pdf is copied next to the source.
Then the framework checks run with fixed outputs (verify_pdf.py --pages/--contains, text dump under
autopilot/runs/<day>/<slug>/<kind>.txt, verify_layout.py) and their results are printed.
Exit 0: compiled and every check passed. 1: compiled, a check failed. 2: refused or the compile failed.
"""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SLUG = re.compile(r"[A-Za-z0-9._-]+")            # the marker-key alphabet
DAY = re.compile(r"\d{4}-\d{2}-\d{2}")
ENGINES = ("pdflatex", "xelatex", "lualatex")


def _apply_email() -> str:
    """candidate.email from autopilot/profile.json (or $AUTOPILOT_PROFILE), else $AUTOPILOT_APPLY_EMAIL, else ""."""
    path = Path(os.environ.get("AUTOPILOT_PROFILE") or ROOT / "autopilot" / "profile.json")
    try:
        email = json.loads(path.read_text(encoding="utf-8")).get("candidate", {}).get("email")
    except (OSError, ValueError, AttributeError):
        email = None
    return email.strip() if isinstance(email, str) and email.strip() else os.environ.get("AUTOPILOT_APPLY_EMAIL", "").strip()


APPLY_EMAIL = _apply_email()
TINYTEX_BIN = Path.home() / "Library/TinyTeX/bin/universal-darwin"
SKILL = ".claude/skills/job-application-assistant"
# kind -> (folder, file pattern, template guide, stock engine, stock page limit)
KINDS = {
    "cv": ("cv", "main_{slug}.tex", "05-cv-templates.md", "lualatex", 2),
    "cover": ("cover_letters", "cover_{slug}.tex", "06-cover-letter-templates.md", "xelatex", 1),
}
TIMEOUT = 300
SANDBOX_EXEC = "/usr/bin/sandbox-exec"
# Container sandbox for hosts without sandbox-exec. Pull the image once (install.ps1 does); runs never pull.
TEX_IMAGE = os.environ.get("AUTOPILOT_TEX_IMAGE", "texlive/texlive:TL2025-historic")
TEX_CACHE_VOLUME = "autopilot-texmf-var"          # font caches, so luaotfload does not rebuild them on every run


class Refused(Exception):
    pass


def template(root: Path, guide: str, stock_engine: str, stock_pages: int) -> tuple:
    """(engine, page limit) from the guide's ACTIVE-TEMPLATE block; stock defaults when there is no block.
    A block whose toolchain is not one of ENGINES, or whose source is not .tex, is refused (fail closed)."""
    text = (root / SKILL / guide).read_text(encoding="utf-8")
    m = re.search(r"<!--\s*BEGIN ACTIVE-TEMPLATE.*?-->(.*?)<!--\s*END ACTIVE-TEMPLATE\s*-->", text, re.S)
    if not m:
        return stock_engine, stock_pages
    block = m.group(1)
    ext = re.search(r"Source extension:\**\s*`?([.\w]+)`?", block)
    if not ext or ext.group(1) != ".tex":
        raise Refused(f"{guide}: active template source is not .tex")
    cmd = re.search(r"Compile command:\**\s*(.*)", block)
    engine = re.search(r"\b(" + "|".join(ENGINES) + r")\b", cmd.group(1)) if cmd else None
    if not engine:
        raise Refused(f"{guide}: active template compile command names no supported TeX engine")
    pages = re.search(r"Page limit:\**\s*exactly\s+(\d+)", block)
    if not pages:
        raise Refused(f"{guide}: active template declares no exact page limit")
    return engine.group(1), int(pages.group(1))


def run_dir(root: Path, slug: str) -> Path | None:
    """Newest autopilot/runs/<YYYY-MM-DD>/<slug>/ (the pipeline creates today's before drafting)."""
    runs = root / "autopilot" / "runs"
    days = sorted((p for p in runs.iterdir() if DAY.fullmatch(p.name)), reverse=True) if runs.is_dir() else []
    for day in days:
        d = day / slug
        if d.is_dir() and not d.is_symlink() and not day.is_symlink():
            return d
    return None


def engine_path(engine: str) -> str:
    local = TINYTEX_BIN / engine
    found = str(local) if local.is_file() else shutil.which(engine)
    if not found:
        raise Refused(f"{engine} not found")
    return found


def resolve(root: Path, kind: str, slug: str) -> tuple:
    if kind not in KINDS or not SLUG.fullmatch(slug) or slug in (".", ".."):
        raise Refused("usage: compile_tex.py cv|cover <slug>")
    folder_name, pattern, guide, stock_engine, stock_pages = KINDS[kind]
    folder = root / folder_name
    tex = folder / pattern.format(slug=slug)
    if tex.is_symlink() or not tex.is_file() or tex.resolve().parent != folder.resolve():
        raise Refused(f"{tex.relative_to(root)} not found")
    engine, pages = template(root, guide, stock_engine, stock_pages)
    return folder, tex, engine, pages


def _q(path) -> str:
    return '"' + str(path).replace("\\", "\\\\").replace('"', '\\"') + '"'


def sandbox_profile(folder: Path, out: Path) -> str:
    home = Path.home().resolve()
    tinytex = TINYTEX_BIN.resolve().parents[1] if TINYTEX_BIN.exists() else home / "Library" / "TinyTeX"
    private = ("/Users", "/Volumes", "/private/tmp", "/private/var/folders")
    keep = (folder.resolve(), Path(out).resolve())
    return "\n".join([
        "(version 1)",
        "(allow default)",
        "(deny network*)",
        "(deny file-read* " + " ".join(f"(subpath {_q(p)})" for p in private) + ")",
        "(allow file-read* " + " ".join(f"(literal {_q(p)})" for p in ("/Users", home, home / "Library"))
        + f" (subpath {_q(tinytex)}) " + " ".join(f"(subpath {_q(p)})" for p in keep) + ")",
        "(deny file-write* " + " ".join(f"(subpath {_q(p)})" for p in private) + ")",
        f"(allow file-write* (subpath {_q(tinytex / 'texmf-var')}) (subpath {_q(Path(out).resolve())}))",
    ])


TEX_FLAGS = ("-no-shell-escape", "-interaction=nonstopmode", "-halt-on-error")
TEX_ENV = {"openin_any": "p", "openout_any": "p", "shell_escape": "f"}


def docker_cmd(docker: str, engine: str, tex: Path, out: Path) -> list:
    """The engine in a throwaway container: no network, no capabilities, read-only root, and the only host paths it
    can see are the document's folder (read-only) and the private output directory."""
    folder, out = tex.parent.resolve(), Path(out).resolve()
    for p in (folder, out):
        if "," in str(p):                         # --mount is comma-separated; a comma would split the path
            raise Refused(f"path contains a comma, cannot mount it: {p}")
    env = {**TEX_ENV, "HOME": "/tmp", "TEXMFVAR": "/texmf-var"}
    return [docker, "run", "--rm", "--pull", "never", "--network", "none", "--cap-drop", "ALL",
            "--security-opt", "no-new-privileges", "--read-only", "--tmpfs", "/tmp", "--pids-limit", "256",
            "--mount", f"type=bind,source={folder},target=/doc,readonly",
            "--mount", f"type=bind,source={out},target=/out",
            "--mount", f"type=volume,source={TEX_CACHE_VOLUME},target=/texmf-var",
            *(a for k, v in env.items() for a in ("-e", f"{k}={v}")),
            "-w", "/doc", TEX_IMAGE, engine, *TEX_FLAGS, "-output-directory=/out", tex.name]


def sandboxed_cmd(engine: str, tex: Path, out: str) -> tuple:
    """(argv, env) running the engine in this host's sandbox. Refused when there is none: TeX never runs bare."""
    if Path(SANDBOX_EXEC).is_file():
        env = {**os.environ, "PATH": f"{TINYTEX_BIN}:/opt/homebrew/bin:{os.environ.get('PATH', '')}", **TEX_ENV}
        return [SANDBOX_EXEC, "-p", sandbox_profile(tex.parent, Path(out)), engine_path(engine), *TEX_FLAGS,
                f"-output-directory={out}", tex.name], env
    docker = shutil.which("docker")
    if docker:
        return docker_cmd(docker, engine, tex, Path(out)), dict(os.environ)
    raise Refused("no TeX sandbox (sandbox-exec on macOS, Docker elsewhere); refusing to run TeX unsandboxed")


def compile_once(engine: str, tex: Path, out: str, run) -> tuple:
    cmd, env = sandboxed_cmd(engine, tex, out)
    proc = run(cmd, cwd=str(tex.parent), env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
               stderr=subprocess.STDOUT, text=True, errors="replace", timeout=TIMEOUT)
    log = Path(out) / (tex.stem + ".log")
    log_text = log.read_text(encoding="utf-8", errors="replace") if log.exists() else (proc.stdout or "")
    return proc.returncode, log_text


def compile_pdf(tex: Path, engine: str, run=subprocess.run) -> Path:
    with tempfile.TemporaryDirectory(prefix="autopilot-tex-") as out:
        for _ in range(3):                        # rerun while LaTeX asks for it (references, page totals)
            code, log = compile_once(engine, tex, out, run)
            if code != 0:
                tail = "\n".join(log.splitlines()[-40:])
                raise Refused(f"{engine} failed on {tex.name} (exit {code}):\n{tail}")
            if not re.search(r"Rerun to get|rerunfilecheck|Label\(s\) may have changed", log):
                break
        built = Path(out) / (tex.stem + ".pdf")
        if not built.is_file():
            raise Refused(f"{engine} produced no PDF for {tex.name}")
        target = tex.with_suffix(".pdf")
        target.unlink(missing_ok=True)            # never write through a pre-existing symlink
        shutil.copyfile(built, target)
        return target


FOOTER_PROBLEM = "colliding with the footer"


def only_footer_band(output: str) -> bool:
    """True when verify_layout's only complaints are footer-band collisions."""
    _, sep, tail = output.partition("LAYOUT PROBLEMS:")
    items = [l.strip()[2:] for l in tail.splitlines() if l.strip().startswith("- ")]
    return bool(sep) and bool(items) and all(FOOTER_PROBLEM in i for i in items)


def no_page_footer(tex: Path) -> bool:
    """verify_layout reserves the bottom band for a page number. A template that clears the footer
    (jake-1page: \\fancyhf{} + \\fancyfoot{}, or pagestyle empty) and never prints \\thepage has none,
    so body text in that band is a full page, not a collision."""
    try:
        src = re.sub(r"(?<!\\)%.*", "", tex.read_text(encoding="utf-8", errors="replace"))
    except OSError:
        return False
    cleared = re.search(r"\\fancyfoot\{\s*\}", src) and re.search(r"\\fancyhf\{\s*\}", src)
    empty = re.search(r"\\pagestyle\{empty\}", src)
    return bool(cleared or empty) and "\\thepage" not in src and not re.search(r"\\fancyfoot\[[^]]*\]\{\s*\S", src)


def checks(root: Path, kind: str, slug: str, pdf: Path, pages: int, run=subprocess.run) -> int:
    rel = pdf.relative_to(root).as_posix()
    verify = [sys.executable, str(root / "tools" / "verify_pdf.py"), rel, "--pages", str(pages),
              "--contains", APPLY_EMAIL] if APPLY_EMAIL else [sys.executable, str(root / "tools" / "verify_pdf.py"), rel,
                                                             "--pages", str(pages)]
    if kind == "cv":
        verify.append("--ascii-dates")
    dump = run_dir(root, slug)
    if dump is not None:
        txt = dump / f"{kind}.txt"
        txt.unlink(missing_ok=True)
        verify += ["--dump-text", txt.relative_to(root).as_posix()]
    layout = [sys.executable, str(root / "tools" / "verify_layout.py"), rel]
    worst = 0
    for cmd in (verify, layout):
        proc = run(cmd, cwd=str(root), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                   text=True, errors="replace", timeout=TIMEOUT)
        name = Path(cmd[1]).name
        print(f"--- {name} (exit {proc.returncode})")
        print((proc.stdout or "").strip())
        if proc.returncode == 2 and name == "verify_layout.py":
            continue                              # exit 2 = layout check skipped (no Poppler), never a verdict
        if proc.returncode == 1 and name == "verify_layout.py" and only_footer_band(proc.stdout or "") \
                and no_page_footer(pdf.with_suffix(".tex")):
            print("footer-band check not applicable: this template prints no page footer")
            continue
        worst = max(worst, 1 if proc.returncode else 0)
    if dump is not None:
        print(f"text layer: {(dump / f'{kind}.txt').relative_to(root).as_posix()}")
    return worst


def main(argv=None, root: Path = ROOT, run=subprocess.run) -> int:
    argv = sys.argv[1:] if argv is None else list(argv)
    try:
        if len(argv) != 2:
            raise Refused("usage: compile_tex.py cv|cover <slug>")
        kind, slug = argv
        folder, tex, engine, pages = resolve(root, kind, slug)
        pdf = compile_pdf(tex, engine, run)
    except Refused as e:
        print(f"refused: {e}", file=sys.stderr)
        return 2
    except (OSError, subprocess.SubprocessError) as e:
        print(f"refused: {type(e).__name__}: {e}", file=sys.stderr)
        return 2
    print(f"compiled: {pdf.relative_to(root).as_posix()} (engine {engine}, page limit {pages})")
    try:
        return checks(root, kind, slug, pdf, pages, run)
    except (OSError, subprocess.SubprocessError) as e:
        print(f"checks failed to run: {type(e).__name__}: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
