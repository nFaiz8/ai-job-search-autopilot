"""Run one judgment stage through headless Claude Code and validate the JSON it writes."""
import json
import os
import re
import shlex
import signal
import subprocess
from pathlib import Path
from string import Template

from autopilot import candidate
from autopilot.paths import TINYTEX_BIN
from autopilot.pdfcheck import upload_problems

READ_SCOPED = [
    "Read(/CLAUDE.md)", "Read(/.claude/skills/job-application-assistant/**)", "Read(/autopilot/**)",
    "Read(/cv/**)", "Read(/cover_letters/**)", "Read(/submit/**)",
]
# What the /apply workflow (.claude/commands/apply.md) and prompts/draft.md read beyond READ_SCOPED: the command itself,
# the CV template skeleton/manifest, the master CV (05's ACTIVE-TEMPLATE block), documents/README.md's subfolder
# naming rule, and the company research cache. Nothing outside the repo.
DRAFT_READS = [
    "Read(/.claude/commands/**)", "Read(/templates/**)", "Read(/documents/cv/**)", "Read(/documents/README.md)",
    "Read(/company_research/**)",
]
# The draft stage's only shell access: one wrapper that validates its two arguments and runs TeX without shell escape
# inside a sandbox (autopilot/tools/compile_tex.py). Must match prompts/draft.md exactly.
COMPILE_CMD = "autopilot/.venv/bin/python -I autopilot/tools/compile_tex.py"   # -I: no PYTHON* env, no cwd on sys.path
# Always passed as --disallowedTools. Deny beats allow, so none of these may cover the repo itself
# (a blanket Read(~/**) would deny the in-repo reads too; reads outside the repo are already refused
# headless because nothing allows them, verified live).
DENY_TOOLS = [
    "Read(/autopilot/.browser-profile/**)", "Read(/autopilot/gmail_client_secret.json)",
    "Read(/autopilot/.venv/**)", "Read(/autopilot/gmail_token*)", "Read(/.env*)", "Read(/.git/**)",
    "Read(/documents/diplomas/**)", "Read(/documents/references/**)", "Read(/documents/linkedin/**)",
    "Read(~/.ssh/**)", "Read(~/.aws/**)", "Read(~/.config/**)", "Read(~/.gnupg/**)",
    "Read(~/.claude.json)", "Read(~/.claude/**)", "Read(~/Library/**)",
]
# Pinned per stage so the unattended run never inherits the interactive session's settings. Measured 2026-10-15 on one
# evaluation: Opus at effort "high" took 394 s, at "medium" 29 s with the same verdict. Drafting keeps "high".
MODEL = "opus"
STAGE_MODEL = {"evaluate": "sonnet"}   # 2026-11-16 user: scoring on Sonnet to save quota; drafting stays Opus
STAGE_EFFORT = {"evaluate": "medium", "answer": "medium", "draft": "high"}
DEFAULT_EFFORT = "medium"
_DAY = re.compile(r"\d{4}-\d{2}-\d{2}")
_SLUG = re.compile(r"[A-Za-z0-9._-]+")


def _job_dir_rule(day, slug) -> str:
    """The one runs/ folder a stage may write: autopilot/runs/<day>/<slug>/. Anything odd is refused."""
    day = day.isoformat() if hasattr(day, "isoformat") else str(day)
    if not _DAY.fullmatch(day) or not _SLUG.fullmatch(slug or "") or slug in (".", "..") or "*" in slug:
        raise ValueError(f"invalid job scope {day!r}/{slug!r}")
    return f"/autopilot/runs/{day}/{slug}/**"


def evaluate_tools(day, slug) -> list:
    """Reads the candidate files and the posting; writes evaluation.json in this job's folder only. No Glob/Grep."""
    return [*READ_SCOPED, f"Write({_job_dir_rule(day, slug)})"]


def answer_tools(day, slug) -> list:
    return [*READ_SCOPED, f"Write({_job_dir_rule(day, slug)})"]


def draft_tools(day, slug) -> list:
    """The unattended /apply run. It reads untrusted posting text, so: no bare Read/Edit/Write, no Glob/Grep, no
    shell beyond the compile wrapper, writes only this job's two .tex sources and its runs/ folder. The pipeline
    (not the model) copies the compiled PDFs into submit/<slug>/."""
    job = _job_dir_rule(day, slug)
    writes = [f"/cv/main_{slug}.tex", f"/cover_letters/cover_{slug}.tex", job]
    return [*READ_SCOPED, *DRAFT_READS,
            *(f"Write({w})" for w in writes), *(f"Edit({w})" for w in writes),
            "Agent", "WebSearch", "WebFetch", "Skill(job-application-assistant)",
            f"Bash({COMPILE_CMD}:*)"]


class StageError(Exception):
    pass


PROJECT_SETTINGS = (".claude/settings.json", ".claude/settings.local.json")


def project_denies(root: Path) -> list:
    """Headless stages must get only the tools named by the autopilot. The project's own settings pre-allow shell
    commands for interactive use (verify_pdf.py --dump-text writes to any path, the bun CLIs, pdftotext...), and
    allow rules from every settings source are merged, so each Bash/WebFetch/MCP allow found there is denied here.
    Unreadable or malformed settings fail closed."""
    out = []
    for rel in PROJECT_SETTINGS:
        path = Path(root) / rel
        if not path.exists():
            continue
        try:
            allow = (json.loads(path.read_text(encoding="utf-8")).get("permissions") or {}).get("allow") or []
        except (OSError, ValueError, AttributeError) as e:
            raise StageError(f"cannot read {rel} to neutralise its allow rules: {e!r}") from e
        if not isinstance(allow, list):
            raise StageError(f"{rel}: permissions.allow is not a list")
        out += [r for r in allow if isinstance(r, str) and r.split("(", 1)[0] in ("Bash", "WebFetch") or
                isinstance(r, str) and r.startswith("mcp__")]
    return list(dict.fromkeys(out))


def _build_cmd(claude_bin: str, prompt: str, tools: list, extra_deny=(), effort: str = DEFAULT_EFFORT,
               model: str = MODEL) -> list:
    """--tools limits which built-in tools exist; --allowedTools alone only pre-approves.
    --strict-mcp-config with no --mcp-config keeps every MCP connector out of the session."""
    base = list(dict.fromkeys(t.split("(", 1)[0] for t in tools))
    # Claude Code 2.1 only matches path-scoped edit permissions written as Edit(...) rules
    # (a Write(path) rule alone is never granted headless), so mirror each one.
    allowed = [*tools, *(f"Edit{t[5:]}" for t in tools if t.startswith("Write(") and f"Edit{t[5:]}" not in tools)]
    return [*shlex.split(claude_bin), "-p", prompt, "--output-format", "json", "--model", model, "--effort", effort,
            "--tools", *base, "--strict-mcp-config", "--disallowedTools", *DENY_TOOLS,
            *(d for d in extra_deny if d not in allowed), "--allowedTools", *allowed]


def run_stage(settings, name: str, vars: dict, tools: list, output_path: Path, timeout: int, validate) -> dict:
    output_path = Path(output_path)
    sidecar = Path(str(output_path) + ".claude.json")
    try:
        template = (settings.autopilot / "prompts" / f"{name}.md").read_text(encoding="utf-8")
        prompt = Template(template).substitute({**vars, "output_path": str(output_path)})
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.unlink(missing_ok=True)
        cmd = _build_cmd(settings.claude_bin, prompt, tools, project_denies(settings.root),
                         STAGE_EFFORT.get(name, DEFAULT_EFFORT), STAGE_MODEL.get(name, MODEL))
    except (OSError, KeyError, ValueError, UnicodeError) as e:
        raise StageError(f"{name}: cannot prepare stage: {e!r}") from e
    env = {**os.environ, "PATH": f"{TINYTEX_BIN}:/opt/homebrew/bin:{os.environ.get('PATH', '')}"}
    glm = _glm_backend() if name in GLM_STAGES else None
    if glm:
        try:
            return _run_once(name, _glm_cmd(cmd, glm), _glm_env(env, glm), settings, output_path, sidecar,
                             timeout, validate)
        except StageError:
            output_path.unlink(missing_ok=True)       # GLM failed or wrote bad output: redo it on Claude
    return _run_once(name, cmd, env, settings, output_path, sidecar, timeout, validate)


# --- GLM (the user's own vLLM server, free) for cheap stages; Claude is the fallback --------------------------
GLM_STAGES = {"evaluate"}                     # 2026-11-16 user: score fit on GLM when the home server answers
GLM_CONFIG = Path.home() / ".config/opencode/opencode.json"
_GLM_CACHE: dict = {}


def _glm_backend():
    """(base_url, api_key, model) when the GLM server answers, else None. Probed once per process.
    AUTOPILOT_GLM=0 turns it off."""
    if os.environ.get("AUTOPILOT_GLM", "1") == "0":
        return None
    if "v" not in _GLM_CACHE:
        _GLM_CACHE["v"] = None
        try:
            prov = json.loads(GLM_CONFIG.read_text())["provider"]["glm"]
            base = prov["options"]["baseURL"].rstrip("/")
            base = base[:-3] if base.endswith("/v1") else base
            key, model = prov["options"]["apiKey"], next(iter(prov["models"]))
            import urllib.request
            req = urllib.request.Request(f"{base}/v1/models", headers={"Authorization": f"Bearer {key}"})
            with urllib.request.urlopen(req, timeout=3) as r:
                if r.status == 200:
                    _GLM_CACHE["v"] = (base, key, model)
        except Exception:  # noqa: BLE001 - any failure means "use Claude"
            pass
    return _GLM_CACHE["v"]


def _glm_cmd(cmd: list, glm) -> list:
    out, skip = [], False
    for i, a in enumerate(cmd):
        if skip:
            skip = False
            continue
        if a in ("--effort", "--model"):
            skip = True
            continue
        out.append(a)
    return [out[0], "--bare", "--model", glm[2], *out[1:]]


def _glm_env(env: dict, glm) -> dict:
    e = {k: v for k, v in env.items() if k != "ANTHROPIC_AUTH_TOKEN"}
    e.update(ANTHROPIC_BASE_URL=glm[0], ANTHROPIC_API_KEY=glm[1], ANTHROPIC_MODEL=glm[2],
             ANTHROPIC_DEFAULT_HAIKU_MODEL=glm[2], ANTHROPIC_DEFAULT_SONNET_MODEL=glm[2],
             ANTHROPIC_DEFAULT_OPUS_MODEL=glm[2], CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC="1")
    return e


def _run_once(name, cmd, env, settings, output_path, sidecar, timeout, validate) -> dict:
    try:
        proc = subprocess.Popen(cmd, cwd=settings.root, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                text=True, env=env, start_new_session=True)
    except OSError as e:
        raise StageError(f"{name}: cannot start claude: {e!r}") from e
    try:
        stdout, stderr = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired as e:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        try:
            stdout, stderr = proc.communicate(timeout=10)
        except Exception:
            stdout, stderr = "", ""
        sidecar.write_text(stdout or stderr or "")
        raise StageError(f"{name}: timed out after {timeout}s") from e
    sidecar.write_text(stdout or stderr or "")
    try:
        cli = json.loads(stdout)
    except ValueError:
        cli = None
    if proc.returncode != 0:
        # The JSON result names the real failure (e.g. "Can't reach the API server"); stderr may hold only warnings.
        why = cli.get("result") if isinstance(cli, dict) and cli.get("is_error") and cli.get("result") else None
        raise StageError(f"{name}: claude exited {proc.returncode}: {str(why)[:500] if why else (stderr or '')[-500:]}")
    if isinstance(cli, dict) and cli.get("is_error"):
        raise StageError(f"{name}: claude reported an error: {str(cli.get('result'))[:500]}")
    if not output_path.exists():
        raise StageError(f"{name}: no output written to {output_path}")
    try:
        data = json.loads(output_path.read_text(encoding="utf-8"))
    except (ValueError, UnicodeError) as e:
        raise StageError(f"{name}: output is not JSON: {e}") from e
    if not isinstance(data, dict):
        raise StageError(f"{name}: output must be a JSON object")
    try:
        problems = validate(data)
    except Exception as e:  # noqa: BLE001 - a crashing validator must never pass output through
        raise StageError(f"{name}: validator crashed: {e!r}") from e
    if problems:
        raise StageError(f"{name}: invalid output: {'; '.join(problems)}")
    return data


def _is_int(x) -> bool:
    return isinstance(x, int) and not isinstance(x, bool)


def check_evaluation(d: dict, expected_key: str | None = None) -> list:
    """Use functools.partial(check_evaluation, expected_key=key) to pin the key."""
    p = []
    if not _is_int(d.get("score")) or not 0 <= d["score"] <= 100:
        p.append("score must be an integer 0-100")
    if d.get("veto") not in ("pass", "fail", "flag"):
        p.append("veto must be pass|fail|flag")
    if not isinstance(d.get("eligible"), bool):
        p.append("eligible must be boolean")
    if not isinstance(d.get("gpa_flag"), bool):
        p.append("gpa_flag must be boolean")
    if d.get("deadline") is not None and not isinstance(d["deadline"], str):
        p.append("deadline must be null or a string")
    caps = d.get("caps_found")
    if not isinstance(caps, list) or not all(isinstance(c, dict) for c in caps):
        p.append("caps_found must be a list of objects")
    else:
        for c in caps:
            if c.get("scope", "company") not in ("company", "role"):     # absent = company (older evaluations)
                p.append('caps_found scope must be "company" or "role"')
                break
    if not d.get("key"):
        p.append("key missing")
    elif expected_key is not None and d["key"] != expected_key:
        p.append(f"key must be {expected_key}")
    return p


SUBMIT_NAMES = candidate.submit_names()      # "<candidate.name> Resume.pdf" / "... Cover Letter.pdf"
CHECKLIST_PROBLEMS = ("checklist_passed must be true", "checklist_passed missing")


def compiled_pdfs(slug: str, cover: bool = True) -> dict:
    """Where compile_tex.py leaves the PDFs the draft stage built: draft key -> repo-relative path.
    cover=False: the CV-only draft (no cover letter is written unless a form requires one)."""
    out = {"cv_pdf": f"cv/main_{slug}.pdf"}
    if cover:
        out["cover_pdf"] = f"cover_letters/cover_{slug}.pdf"
    return out


def check_draft_stage(root: Path, slug: str):
    """What the draft stage itself must hand back: the two .tex sources it was told to write, both compiled PDFs on
    disk, and the letter text. checklist_passed is not judged here: a failed checklist is parked, not retried."""
    def check(d: dict) -> list:
        p = [f"{k} missing" for k in ("cv_tex", "cover_tex", "cover_text") if k not in d]
        for k, want in (("cv_tex", f"cv/main_{slug}.tex"), ("cover_tex", f"cover_letters/cover_{slug}.tex")):
            if k in d and d[k] != want:
                p.append(f"{k} must be {want}")
        if not isinstance(d.get("cover_text"), str) or not d["cover_text"].strip():
            p.append("cover_text must be a non-empty string")
        for rel in compiled_pdfs(slug).values():
            f = Path(root) / rel
            try:
                ok = not f.is_symlink() and f.is_file()
                if ok:
                    with f.open("rb") as fh:
                        ok = fh.read(5) == b"%PDF-"
            except OSError:
                ok = False
            if not ok:
                p.append(f"compiled PDF missing or not a PDF: {rel}")
        return p
    return check


def check_draft(root: Path, slug: str | None = None, pdf_text=None):
    """A stored draft (after the pipeline copied the PDFs): uploads live directly under <root>/submit/<slug>/, and each
    must pass the upload check (a real PDF whose text carries the application email). slug defaults to cv_pdf's folder."""
    def check(d: dict) -> list:
        # The cover letter is optional (2026-11-16): cover_pdf absent/None means a CV-only draft with no cover text.
        # A draft that has a cover letter must pass every check it always did.
        p = [f"{k} missing" for k in ("cv_pdf", "checklist_passed") if k not in d]
        if d.get("checklist_passed") is not True:
            p.append("checklist_passed must be true")
        has_cover = d.get("cover_pdf") is not None
        text = d.get("cover_text", "")
        if has_cover and (not isinstance(text, str) or not text.strip()):
            p.append("cover_text must be a non-empty string")
        if not has_cover and text not in ("", None):
            p.append("cover_text must be empty without a cover_pdf")
        base = Path(root).resolve() / "submit"
        for k in ("cv_pdf", "cover_pdf"):
            if k not in d or (k == "cover_pdf" and d[k] is None):
                continue                       # cv_pdf already reported as missing; no cover letter is fine
            v = d[k]
            if not isinstance(v, str) or not v or Path(v).is_absolute():
                p.append(f"{k} must be a relative path")
                continue
            full = (Path(root) / v).resolve()
            folder = base / slug if slug else full.parent
            if full.parent != folder or folder.parent != base:
                p.append(f"{k} must be directly under submit/<slug>/: {v}")
            elif not full.is_file():
                p.append(f"{k} not found on disk: {v}")
            else:
                p.extend(f"{k}: {x}" for x in upload_problems(Path(root) / v, pdf_text))
        return p
    return check


def check_answers(d: dict) -> list:
    p = []
    values, unknown = d.get("values"), d.get("unknown")
    if not isinstance(values, dict):
        p.append("values must be an object")
        values = {}
    else:
        for k, v in values.items():
            if not (isinstance(v, (str, bool)) or (isinstance(v, list) and all(isinstance(i, str) for i in v))):
                p.append(f"value for {k} must be a string, boolean or list of strings")
    if not isinstance(unknown, list) or not all(isinstance(u, str) for u in unknown):
        p.append("unknown must be a list of strings")
    else:
        both = sorted(set(unknown) & set(values))
        if both:
            p.append(f"keys in both values and unknown: {', '.join(both)}")
    return p
