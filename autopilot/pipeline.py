"""Stages 2-7 for each candidate. Every outcome is recorded; nothing is retried after a submit click."""
import functools
import json
import re
import shutil
import subprocess
import threading
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path

from autopilot.adapters.base import Park, Transient, files_for
from autopilot import ask_user, cvdraft
from autopilot import found as _found
from autopilot import paths as _paths
from autopilot.ats import detect_ats
from autopilot.claude_stage import (CHECKLIST_PROBLEMS, COMPILE_CMD, SUBMIT_NAMES, StageError, answer_tools,
                                    check_answers, check_draft, check_draft_stage, check_evaluation, compiled_pdfs,
                                    draft_tools, evaluate_tools)
from autopilot.guards import no_surprises, pre_submit, validate_answers
from autopilot.ledger import archive_slug
from autopilot.markers import UNKNOWN as MARKER_UNKNOWN
from autopilot.models import Answers, Evaluation, FormPage, SubmitResult
from autopilot.paths import BATCH_SIZE, DRAFT_CAP, DRAFT_WORKERS, EVAL_CAP, EVAL_WORKERS
from autopilot.posting import fetch_posting
from autopilot.report import Outcome
from autopilot.routing import Route, route

MAX_PAGES = 12
CONFIRM_SECONDS = 30
REASON_MAX = 300


@dataclass
class Deps:
    settings: object
    tracker: object
    seen: object
    deny: object
    caps: dict
    markers: object
    accounts: object
    runner: object
    claude: object
    browser: object
    adapter_for: object
    find_link: object
    today: object
    profile: dict | None = None
    drafts_today: int = 0
    pdf_text: object = None        # PDF -> text layer; None means pdfcheck.pdf_text (pdftotext). Tests inject a stub.
    browser_dead: bool = False     # set when new_page() fails: every remaining job is deferred
    compile_fn: object = None      # (root, compile_cmd, slug) -> (exit code, output); None = really run the compile wrapper
    ask: object = None             # (question, options, company, role) -> answer|None; None = never ask (tests). run.py passes ask_user.ask
    liveness: object = None        # url -> "open"|"closed"|"unknown"; None = no check (tests). run.py passes liveness.check
    predrafted: dict = field(default_factory=dict)   # cand.key -> draft dict or the StageError, made in parallel
    lock: object = field(default_factory=threading.Lock)


def _clip(text) -> str:
    return str(text)[:REASON_MAX]


def job_dir(deps, cand) -> Path:
    d = deps.settings.runs / deps.today.isoformat() / archive_slug(cand.company, cand.title)
    d.mkdir(parents=True, exist_ok=True)
    return d


def _rel(deps, p: Path) -> str:
    return Path(p).relative_to(deps.settings.root).as_posix()


def _browser_text(deps):
    if deps.browser is None:
        return None

    def text(url):
        try:
            page = deps.browser.new_page()
        except Exception:
            deps.browser_dead = True           # no browser: every job that reaches the submit step is deferred
            raise
        try:
            page.goto(url, wait_until="domcontentloaded")
            page.wait_for_timeout(2500)
            return page.inner_text("body")
        finally:
            page.close()
    return text


def _slug(cand) -> str:
    return archive_slug(cand.company, cand.title)


def evaluate_job(deps, cand, use_browser: bool = True) -> Evaluation:
    """use_browser=False on worker threads: the Playwright browser belongs to the main thread."""
    d = job_dir(deps, cand)
    posting = d / "posting.md"
    # Same-day reuse: a scan-only pass (--dry-run --drafts 0) already scored this job today; don't score it twice.
    prior = d / "evaluation.json"
    if prior.is_file() and posting.is_file():
        try:
            old = json.loads(prior.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            old = None
        if isinstance(old, dict) and not check_evaluation(old, expected_key=cand.key):
            return Evaluation.from_dict({**old, "key": cand.key})
    # Always fetched fresh: a posting.md already on disk may have been written by another stage, not fetch_posting.
    text = fetch_posting(deps.settings, cand, deps.runner, _browser_text(deps) if use_browser else None)
    posting.write_text(text, encoding="utf-8")
    out = deps.claude("evaluate", {"posting_path": _rel(deps, posting), "company": cand.company, "title": cand.title,
                                   "location": cand.location, "url": cand.url, "key": cand.key},
                      evaluate_tools(deps.today, _slug(cand)), d / "evaluation.json",
                      900, functools.partial(check_evaluation, expected_key=cand.key))
    return Evaluation.from_dict({**out, "key": cand.key})


def _existing_draft(deps, slug: str) -> dict | None:
    """A draft from an earlier run (e.g. a dry run) is reused only if it still passes the draft validator."""
    check = check_draft(deps.settings.root, slug, deps.pdf_text)
    for prev in sorted(deps.settings.runs.glob(f"*/{slug}/draft.json"), reverse=True):
        try:
            d = json.loads(prev.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(d, dict) and d.get("checklist_passed") is True and check(d) == []:
            return d
    return None


def _finish_draft(deps, slug: str, out: dict, d: Path, cover: bool = True) -> dict:
    """The pipeline, not the model, puts the uploads in place: copy the compiled PDFs into submit/<slug>/ and record
    their paths. The stored draft must then pass check_draft (minus the checklist verdict, which process_job parks)."""
    root = deps.settings.root
    folder = deps.settings.submit / slug
    draft = dict(out)
    try:
        folder.mkdir(parents=True, exist_ok=True)
        for key, rel in compiled_pdfs(slug, cover).items():
            src, dst = root / rel, folder / SUBMIT_NAMES[key]
            if src.is_symlink() or not src.is_file():
                raise StageError(f"draft: compiled PDF missing: {rel}")
            dst.unlink(missing_ok=True)            # never write through a symlink left in submit/
            shutil.copyfile(src, dst)
            draft[key] = dst.relative_to(root).as_posix()
        (d / "draft.json").write_text(json.dumps(draft, indent=1), encoding="utf-8")
    except OSError as e:
        raise StageError(f"draft: could not stage the PDFs: {type(e).__name__}: {e}") from e
    problems = [p for p in check_draft(root, slug, deps.pdf_text)(draft) if p not in CHECKLIST_PROBLEMS]
    if problems:
        raise StageError(f"draft: invalid output: {'; '.join(problems)}")
    return draft


def _draft(deps, cand, ev, d: Path) -> dict:
    if cand.key in deps.predrafted:          # drafted on a worker thread by _predraft
        got = deps.predrafted.pop(cand.key)
        if isinstance(got, BaseException):
            raise got
        return got
    slug = _slug(cand)
    found = _existing_draft(deps, slug)
    if found:
        # The answer stage reads today's draft.json (its cover_text is the essay source): copy the reused one in.
        try:
            (d / "draft.json").write_text(json.dumps(found, indent=1), encoding="utf-8")
        except OSError as e:
            raise StageError(f"draft: could not write the reused draft: {type(e).__name__}: {e}") from e
        return found
    with deps.lock:
        deps.drafts_today += 1                # --drafts N still caps how many jobs get drafted per run
    try:
        out = cvdraft.cv_only_draft(deps.settings.root, slug, cand.title, COMPILE_CMD, ev.sector, ev.summary,
                                    deps.compile_fn)
    except (RuntimeError, ValueError, OSError, subprocess.SubprocessError) as e:
        raise StageError(f"draft: {e}") from e
    return _finish_draft(deps, slug, out, d, cover=False)


def _cover_draft(deps, cand, d: Path) -> dict:
    """The cover letter, on demand (not counted against the draft cap): the Opus draft stage (prompts/draft.md) keeps the fixed CV and writes a letter."""
    slug = _slug(cand)
    out = deps.claude("draft", {"company": cand.company, "title": cand.title, "url": cand.url, "slug": slug,
                                "compile": COMPILE_CMD, "posting_path": _rel(deps, d / "posting.md"),
                                "evaluation_path": _rel(deps, d / "evaluation.json")},
                      draft_tools(deps.today, slug), d / "draft.json", 3600,
                      check_draft_stage(deps.settings.root, slug))
    return _finish_draft(deps, slug, out, d)


def _settle_cover(deps, cand, draft: dict, form, ans, d: Path) -> str | None:
    """Cover-letter fields (2026-11-16): an optional one stays empty; a required one gets a letter, written now if the
    draft has none. Returns a park reason, else None. Mutates ans and draft."""
    for f in form.fields:
        if f.kind == "file" and not f.required and ans.values.get(f.key) == "@cover":
            del ans.values[f.key]
    if draft.get("cover_pdf") or not any(f.kind == "file" and f.required and ans.values.get(f.key) == "@cover"
                                         for f in form.fields):
        return None
    try:
        draft.update(_cover_draft(deps, cand, d))
    except StageError as e:
        return _clip(f"cover letter required, draft failed: {e}")
    if draft.get("checklist_passed") is not True:
        return _clip("cover letter required, verification failed: " + " - ".join(
            str(x) for x in (draft.get("checklist_failures") or [])))
    return None


def _unknown_marker(problems: list) -> str | None:
    """The marker problem that means an earlier click's outcome is unknown (never parked: verify manually)."""
    return next((p for p in problems if str(p).startswith(MARKER_UNKNOWN)), None)


def _submit(deps, cand, ev, draft: dict, d: Path) -> SubmitResult:
    page, clicked = None, False
    try:
        try:
            early = deps.markers.blocked(cand.key, cand.url)
        except ValueError:
            early = None                       # an invalid key is reported by pre_submit
        if early:                              # nothing is opened or filled for a posting that has a marker
            return SubmitResult("verify_manually" if early.startswith(MARKER_UNKNOWN) else "parked", _clip(early))
        ats = detect_ats(cand.url)
        adapter = deps.adapter_for(ats)
        files = files_for(deps.settings.root, draft, deps.pdf_text)
        adapter.deps = {"accounts": deps.accounts, "find_link": deps.find_link, "profile": deps.profile,
                        "files": files}
        try:
            page = deps.browser.new_page()
        except Exception as e:  # noqa: BLE001 - the browser context is gone: nothing more can be submitted this run
            deps.browser_dead = True
            return SubmitResult("deferred", _clip(f"browser unavailable: {type(e).__name__}: {e}"))
        adapter.open(page, cand.url)
        pages, idx = [], 0
        while True:
            blockers = adapter.blockers(page)
            if blockers:
                return SubmitResult("parked", _clip("; ".join(blockers)))
            adapter.prepare_page(page, {})
            (d / f"page{idx}.html").write_text(page.content(), encoding="utf-8")
            form = adapter.dump(page, idx)
            (d / f"form{idx}.json").write_text(json.dumps(form.to_dict(), indent=1))
            if form.fields:
                ans = Answers.from_dict(deps.claude(
                    "answer", {"company": cand.company, "title": cand.title, "page_index": str(idx),
                               "form_path": _rel(deps, d / f"form{idx}.json"),
                               "draft_path": _rel(deps, d / "draft.json"),
                               "evaluation_path": _rel(deps, d / "evaluation.json"),
                               "posting_path": _rel(deps, d / "posting.md")},
                    answer_tools(deps.today, _slug(cand)), d / f"answers{idx}.json", 900, check_answers))
            else:
                ans = Answers()            # nothing to answer (e.g. Workday's Review step); pre_submit judges it
            why = _settle_cover(deps, cand, draft, form, ans, d)
            if why:
                return SubmitResult("parked", _clip(why))
            adapter.deps["files"] = files_for(deps.settings.root, draft, deps.pdf_text)
            asked = _ask_unknowns(deps, cand, form, ans)
            if asked:
                return SubmitResult("parked", _clip(asked))
            problems = validate_answers(form, ans, has_cover=bool(draft.get("cover_pdf")))
            if problems:
                return SubmitResult("parked", _clip("; ".join(problems[:5])))
            files = files_for(deps.settings.root, draft, deps.pdf_text)     # re-checked right before upload
            adapter.fill(page, form, ans, files)
            form, ans, after = _settle_revealed(adapter, page, idx, form, ans, files)
            surprises = no_surprises(form, after, answers=ans)
            if surprises:
                return SubmitResult("parked", _clip("; ".join(surprises[:3])))
            pages.append((form, ans))
            if adapter.is_final(page):
                break
            adapter.next_page(page)
            idx += 1
            if idx >= MAX_PAGES:
                return SubmitResult("parked", f"more than {MAX_PAGES} form pages")
        problems = pre_submit(company=cand.company, key=cand.key, url=cand.url, evaluation=ev, pages=pages,
                              tracker=deps.tracker, caps=deps.caps, deny=deps.deny, markers=deps.markers,
                              today=deps.today, daily_cap=deps.settings.daily_cap,
                              allow_empty_final=bool(getattr(adapter, "final_page_may_be_empty", False)))
        if not problems:
            # Resume-parse autofill can rewrite the page after fill's read-back: look once more before the click.
            # (base.py has no reusable read-back helper; fill() verifies inline, so the recheck is structural only.)
            problems = no_surprises(form, _without_exempt(adapter, form, adapter.dump(page, idx)), answers=ans)
        filled = d / "filled.png"
        page.screenshot(path=str(filled), full_page=True)
        unknown = _unknown_marker(problems)
        if unknown:
            return SubmitResult("verify_manually", _clip(unknown), [str(filled)])
        if problems:
            return SubmitResult("parked", _clip("; ".join(problems[:5])), [str(filled)])
        try:
            adapter.pre_click_check(page)           # e.g. Workday's late résumé-parse recheck; nothing clicked yet
        except Park as e:
            return SubmitResult("parked", _clip(e), [str(filled)])
        if deps.settings.dry_run:
            return SubmitResult("dry_run", "stopped before submit", [str(filled)])
        if deps.settings.pause.exists():            # PAUSE is honoured mid-run, not only at start-up
            return SubmitResult("dry_run", "paused mid-run", [str(filled)])
        try:
            deps.markers.begin(cand.key, cand.url)
        except FileExistsError:
            why = deps.markers.blocked(cand.key, cand.url) or "a submit marker already exists"
            return SubmitResult("verify_manually" if why.startswith(MARKER_UNKNOWN) else "parked", _clip(why),
                                [str(filled)])
        clicked = True
        adapter.submit(page)
        for _ in range(CONFIRM_SECONDS):
            page.wait_for_timeout(1000)
            try:
                ok = adapter.confirmed(page)
            except Exception:  # noqa: BLE001 - a flaky read is not an outcome: keep watching until the deadline
                ok = False
            if ok:
                note = ""
                try:
                    deps.markers.done(cand.key, cand.url)
                except Exception as e:  # noqa: BLE001 - confirmed; the .submitting marker still blocks a resubmit
                    note = f"done marker not written: {type(e).__name__}"
                shots = [str(filled)]
                try:
                    done = d / "confirmation.png"
                    page.screenshot(path=str(done), full_page=True)
                    shots.append(str(done))
                except Exception:  # noqa: BLE001 - the submit is confirmed; a missing screenshot changes nothing
                    pass
                return SubmitResult("applied", note, shots)
            try:
                blocked_now = adapter.blockers(page)
            except Exception:  # noqa: BLE001
                blocked_now = []
            if blocked_now:
                return SubmitResult("verify_manually", "CAPTCHA appeared after the submit click - outcome unknown",
                                    [str(filled)] + _after_shot(page, d))
        return SubmitResult("verify_manually", f"no confirmation within {CONFIRM_SECONDS}s",
                            [str(filled)] + _after_shot(page, d))
    # Before the click nothing was sent, so infrastructure failures are retried on a later run ("error": no tracker
    # row, an attempt counted in seen.json). After the click every failure is "verify manually", never retried.
    except Transient as e:
        return SubmitResult("verify_manually" if clicked else "error", _clip(e))
    except Park as e:
        shots = _after_shot(page, d, "park.png") if page is not None else []
        return SubmitResult("verify_manually" if clicked else "parked", _clip(e), shots)
    except StageError as e:
        return SubmitResult("verify_manually" if clicked else "error", _clip(f"answer stage failed: {e}"))
    except Exception as e:  # noqa: BLE001 - never crash the run; a click is never retried
        return SubmitResult("verify_manually" if clicked else "error", _clip(f"error: {type(e).__name__}: {e}"))
    finally:
        if page is not None:
            try:
                page.close()
            except Exception:  # noqa: BLE001
                pass


RACE_LABEL = re.compile(r"\brace\b|racial", re.I)
OTHER_SCHOOL_LABEL = re.compile(r"other.*(school|university|college)|(school|university|college).*other|"
                                r"please specify|if other", re.I)


def _race_answer(f) -> str | list | None:
    """The option for candidate.eeo.race in profile.json (None when unset). Only an option whose first word is that
    race qualifies, and "Asian" never matches a Pacific Islander option."""
    from autopilot import candidate
    want = candidate.race().split()
    if not want:
        return None
    for o in f.options:
        n = re.sub(r"[^a-z ]+", " ", o.casefold()).split()
        if n[:len(want)] == want and not ({"hawaiian", "pacific", "islander"} & set(n) - set(want)):
            return [o] if f.multiple else o
    return None


def _exempt_new(adapter, form, after) -> list:
    """Fields allowed to appear after filling: the free-text school box once the School search chose "Other"."""
    old = {f.key for f in form.fields}
    chose_other = any(str(v).casefold() == "other" for v in (getattr(adapter, "chosen", None) or {}).values())
    return [f for f in after.fields if f.key not in old and chose_other
            and f.kind in ("text", "textarea") and OTHER_SCHOOL_LABEL.search(f.label or "")]


def _without_exempt(adapter, form, after):
    skip = {f.key for f in _exempt_new(adapter, form, after)}
    return FormPage(url=after.url, ats=after.ats, index=after.index, fields=[f for f in after.fields if f.key not in skip],
                    final=after.final)


def _settle_revealed(adapter, page, idx, form, ans, files):
    """Greenhouse's voluntary self-ID reveals Race once Hispanic/Latino is answered. Answer a newly revealed Race
    field from the rules, fill it, and fold it into the form/answers the later checks see. Any other new field
    (beyond the exempt school box) is left for no_surprises to park on. Returns (form, ans, re-dumped page)."""
    after = adapter.dump(page, idx)
    old = {f.key for f in form.fields}
    race = [f for f in after.fields if f.key not in old and RACE_LABEL.search(f.label or "")]
    values = {f.key: _race_answer(f) for f in race}
    if not race or any(v is None for v in values.values()):
        return form, ans, _without_exempt(adapter, form, after)
    extra = Answers(values=values, unknown=[])
    part = FormPage(url=form.url, ats=form.ats, index=form.index, fields=race, final=form.final)
    if validate_answers(part, extra):
        return form, ans, _without_exempt(adapter, form, after)
    adapter.fill(page, part, extra, files)
    form = FormPage(url=form.url, ats=form.ats, index=form.index, fields=list(form.fields) + race, final=form.final)
    ans = Answers(values={**ans.values, **values}, unknown=list(ans.unknown))
    return form, ans, _without_exempt(adapter, form, adapter.dump(page, idx))


ASK_OPTIONS_MAX = 30     # beyond this a dropdown is a truncated searchable list: don't text it


def _ask_unknowns(deps, cand, form, ans) -> str | None:
    """Text the candidate each required question the answer stage left unknown (or empty) and wait for the reply.
    Answers go into ans.values (user-provided, still checked by validate_answers). Returns a park reason if any
    question stays unanswered, else None."""
    if deps.ask is None:
        return None
    unanswered = []
    for f in form.fields:
        v = ans.values.get(f.key)
        empty = v is None or (isinstance(v, str) and not v.strip()) or v == []
        if not f.required or f.kind in ("file", "boolean", "checkbox") or not (f.key in ans.unknown or empty):
            continue
        if f.searchable:
            unanswered.append(f"unknown required field: {f.label} (search-as-you-type list; answer not found in the rules)")
            continue
        options = list(f.options) if f.options else (["Yes", "No"] if f.kind == "yesno" else None)
        if options and len(options) > ASK_OPTIONS_MAX:
            # A long list (schools, countries...) is usually a search-as-you-type box showing only its first
            # page of choices: the right answer is missing from the dump, so a text can't fix it. Park as before.
            unanswered.append(f"unknown required field: {f.label} (searchable list of {len(options)}+ choices,"
                              " answer not among the choices shown)")
            continue
        got = deps.ask(f.label, options, cand.company, cand.title)
        if got is None:
            code = ask_user.pending_code(f.label, deps.settings.autopilot)
            unanswered.append(f"unknown required field: {f.label}" + (f" (asked by text as {code})" if code else ""))
            continue
        ans.values[f.key] = [got] if (f.multiple or f.kind in ("multiselect",)) else got
        if f.key in ans.unknown:
            ans.unknown.remove(f.key)
    return "; ".join(unanswered) or None


def _after_shot(page, d: Path, name: str = "after.png") -> list:
    """What the page showed when the outcome went unknown (or a job parked), so the candidate can see why."""
    try:
        shot = d / name
        page.screenshot(path=str(shot), full_page=True)
        return [str(shot)]
    except Exception:  # noqa: BLE001 - the outcome is already unknown; a missing screenshot changes nothing
        return []


def _record(deps, cand, ev, status: str, note: str, draft: dict | None) -> None:
    row = {"date": deps.today.isoformat(), "company": cand.company, "role": cand.title, "status": status,
           "sector": ev.sector, "role_type": ev.role_type, "channel": "online", "fit_rating": str(ev.score),
           "notes": f"autopilot {deps.today.isoformat()} {_clip(note)}", "source": cand.url,
           "deadline": ev.deadline or ""}
    if draft:
        row["cv_file"], row["cover_letter_file"] = draft.get("cv_tex") or "", draft.get("cover_tex") or ""
    deps.tracker.upsert(row)
    archive = deps.settings.archive / archive_slug(cand.company, cand.title) / "job_posting.md"
    src = job_dir(deps, cand) / "posting.md"
    if not archive.exists() and src.exists():
        archive.parent.mkdir(parents=True, exist_ok=True)
        archive.write_text(src.read_text(encoding="utf-8"), encoding="utf-8")


def _seen(deps, cand, ev, outcome: str) -> None:
    deps.seen.add(cand.key, date=deps.today.isoformat(), score=ev.score, outcome=outcome, url=cand.url)


def _seen_error(deps, cand) -> None:
    prev = deps.seen.data.get(cand.key, {}).get("attempts", 0)
    deps.seen.add(cand.key, date=deps.today.isoformat(), outcome="error", attempts=prev + 1, url=cand.url)


def process_job(deps, cand, ev) -> Outcome:
    ats = detect_ats(cand.url)
    base = dict(company=cand.company, title=cand.title, url=cand.url, score=ev.score, ats=ats)
    r, why = route(ev, ats)
    why = _clip(why)
    if r in (Route.DROP, Route.BELOW):
        _seen(deps, cand, ev, r.value)
        return Outcome(status="dropped" if r == Route.DROP else "below_threshold", reason=why, **base)
    if r == Route.PARK:
        _seen(deps, cand, ev, "parked")
        return Outcome(status="parked", reason=why, **base)
    if r == Route.AUTO and ats == "workday" and deps.profile is None:
        # Not parked: nothing is recorded, so these jobs come back once the candidate fills profile.json.
        return Outcome(status="deferred", reason="Workday paused: profile.json incomplete", **base)
    if r == Route.AUTO:
        from autopilot.caps import company_cap_ok, daily_cap_ok
        ok, cap_why = daily_cap_ok(deps.tracker, deps.today, deps.settings.daily_cap)
        if not ok:
            return Outcome(status="deferred", reason=cap_why, **base)
        ok, cap_why = company_cap_ok(cand.company, deps.tracker, deps.caps, deps.today)
        if not ok:
            _seen(deps, cand, ev, "company_cap")
            return Outcome(status="parked", reason=_clip(cap_why), **base)
    if deps.drafts_today >= DRAFT_CAP and not _existing_draft(deps, archive_slug(cand.company, cand.title)):
        return Outcome(status="deferred", reason=f"draft cap {DRAFT_CAP} reached", **base)
    d = job_dir(deps, cand)
    try:
        draft = _draft(deps, cand, ev, d)
    except StageError as e:
        _seen_error(deps, cand)
        return Outcome(status="error", reason=_clip(e), **base)
    folder = Path(draft["cv_pdf"]).parent.as_posix()
    live = not deps.settings.dry_run          # a dry run must leave no tracker row or seen entry past drafting

    def record(status, note):
        if live:
            _record(deps, cand, ev, status, note, draft)

    def mark(outcome):
        if live:
            _seen(deps, cand, ev, outcome)

    if draft.get("checklist_passed") is not True:
        failures = draft.get("checklist_failures")
        failures = failures if isinstance(failures, list) else []
        note = _clip("verification failed: " + " - ".join(str(f) for f in failures))
        record("drafted", note)
        mark("parked")
        return Outcome(status="parked", reason=note, folder=folder, **base)
    if r == Route.NEEDS_ACCOUNT:
        record("drafted", f"needs account ({ats})")
        mark("needs_account")
        return Outcome(status="needs_account", reason=why, folder=folder, **base)
    result = _submit(deps, cand, ev, draft, d)
    # From here on a click may have happened: bookkeeping failures must never change the reported outcome.
    suffix = ""
    if result.status in ("error", "deferred"):        # nothing was clicked: no tracker row, retried later
        if result.status == "error" and live:
            try:
                _seen_error(deps, cand)
            except Exception as e:  # noqa: BLE001
                suffix = f" (bookkeeping failed: {type(e).__name__})"
        return Outcome(status=result.status, reason=_clip(result.reason) + suffix, folder=folder, **base)
    try:
        (d / "result.json").write_text(json.dumps(result.to_dict(), indent=1))
    except Exception as e:  # noqa: BLE001
        suffix = f" (bookkeeping failed: {type(e).__name__})"
    if result.status == "applied":
        try:                                    # keep the evidence next to the uploaded documents
            for shot in result.screenshots:
                src = Path(shot)
                if src.is_file() and not src.is_symlink():
                    dst = deps.settings.submit / _slug(cand) / src.name
                    dst.parent.mkdir(parents=True, exist_ok=True)
                    dst.unlink(missing_ok=True)
                    shutil.copyfile(src, dst)
        except Exception as e:  # noqa: BLE001
            suffix = f" (bookkeeping failed: {type(e).__name__})"
    if result.status != "dry_run":
        if result.status == "applied":
            status, note = "applied", "submitted"
        elif result.status == "verify_manually":
            status, note = "drafted", f"VERIFY MANUALLY - {result.reason}"
        else:
            status, note = "drafted", f"parked - {result.reason}"
        for step in (lambda: record(status, note), lambda: mark(result.status)):
            try:
                step()
            except Exception as e:  # noqa: BLE001
                suffix = f" (bookkeeping failed: {type(e).__name__})"
    return Outcome(status=result.status, reason=_clip(result.reason) + suffix, folder=folder, **base)


def _bookkeeping(fn) -> str:
    """Run a bookkeeping step; '' on success, else a short note. Never raises: the digest must survive."""
    try:
        fn()
        return ""
    except Exception as e:  # noqa: BLE001
        return f" (bookkeeping failed: {type(e).__name__})"


def _write_evaluations(deps, scored) -> None:
    path = deps.settings.runs / deps.today.isoformat() / "evaluations.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps([{"company": c.company, "title": c.title, "url": c.url, **ev.to_dict()}
                                for c, ev in scored], indent=1), encoding="utf-8")


def _needs_draft(deps, cand, ev) -> bool:
    """The same gates process_job applies before it drafts; only jobs passing them are drafted ahead of time."""
    ats = detect_ats(cand.url)
    r, _ = route(ev, ats)
    if r in (Route.DROP, Route.BELOW, Route.PARK):
        return False
    if r == Route.AUTO and ats == "workday" and deps.profile is None:
        return False
    if r == Route.AUTO:
        from autopilot.caps import company_cap_ok, daily_cap_ok
        if not daily_cap_ok(deps.tracker, deps.today, deps.settings.daily_cap)[0]:
            return False
        if not company_cap_ok(cand.company, deps.tracker, deps.caps, deps.today)[0]:
            return False
    return deps.drafts_today < DRAFT_CAP or bool(_existing_draft(deps, _slug(cand)))


def _predraft(deps, pairs) -> None:
    """Draft in parallel; process_job then picks each result up (or its StageError) from deps.predrafted."""
    todo, room = [], DRAFT_CAP - deps.drafts_today
    for c, ev in pairs:                       # best score first; reused drafts do not count against the cap
        if not _needs_draft(deps, c, ev):
            continue
        if _existing_draft(deps, _slug(c)):
            todo.append((c, ev))
        elif room > 0:
            todo.append((c, ev))
            room -= 1

    def one(ce):
        c, ev = ce
        try:
            return c.key, _draft(deps, c, ev, job_dir(deps, c))
        except StageError as e:
            return c.key, e
    if not todo:
        return
    with ThreadPoolExecutor(max_workers=min(DRAFT_WORKERS, len(todo))) as pool:
        for key, got in pool.map(one, todo):
            deps.predrafted[key] = got


def _apply_stated_caps(deps, cand, ev) -> None:
    """A company-wide limit the posting states is recorded in company-caps.json and takes effect at once: deps.caps
    is updated before this job (and the rest of the run) reaches the submit step. Never raises."""
    try:
        from autopilot.caps import record_found_caps, stricter
        from autopilot.ledger import norm_company
        found = [c for c in (ev.caps_found or []) if isinstance(c, dict) and c.get("scope") != "role"]
        if not found:
            return
        if deps.settings.dry_run:        # a dry run writes nothing, but still enforces what it just read
            rules = [(c.get("max"), c.get("window_days")) for c in found
                     if isinstance(c.get("max"), int) and not isinstance(c.get("max"), bool) and c["max"] >= 1]
        else:
            rules = record_found_caps(deps.settings.caps_file, cand.company, found, deps.today)["recorded"]
        key = norm_company(cand.company)
        for rule in rules:
            old = deps.caps.get(key)
            deps.caps[key] = stricter(old, rule) if old else rule
    except Exception:  # noqa: BLE001 - bookkeeping; a failure here never blocks a job
        pass


def _evaluate_batch(deps, batch, outcomes, scored) -> None:
    """Liveness and evaluation on worker threads; a posting that needs the browser to fetch is redone here."""
    def one(cand):
        if deps.liveness is not None:
            try:
                if deps.liveness(cand.url) == "closed":
                    return "closed", None
            except Exception:  # noqa: BLE001 - a broken check never blocks a job
                pass
        try:
            return "ok", evaluate_job(deps, cand, use_browser=False)
        except Exception:  # noqa: BLE001 - retried once on the main thread, where the browser may fetch the posting
            return "retry", None
    with ThreadPoolExecutor(max_workers=max(1, min(EVAL_WORKERS, len(batch)))) as pool:
        results = list(pool.map(one, batch))
    for cand, (kind, val) in zip(batch, results):
        base = dict(company=cand.company, title=cand.title, url=cand.url, ats=detect_ats(cand.url))
        if kind == "retry":
            try:
                kind, val = "ok", evaluate_job(deps, cand)
            except Exception as e:  # noqa: BLE001
                kind, val = "error", e
        if kind == "closed":
            _bookkeeping(lambda: deps.seen.add(cand.key, date=deps.today.isoformat(), outcome="closed", url=cand.url))
            _bookkeeping(deps.seen.save)
            outcomes.append(Outcome(status="closed", reason="posting closed (ATS says so)", **base))
        elif kind == "ok":
            _apply_stated_caps(deps, cand, val)
            scored.append((cand, val))
        else:
            note = _bookkeeping(lambda: _seen_error(deps, cand))
            outcomes.append(Outcome(status="error", reason=_clip(f"evaluate: {val}") + note, **base))


def _search_only(deps, scored, outcomes, tally, reasons) -> None:
    """Search-only mode: nothing is drafted or submitted. A scored job that passes the veto and eligibility gates and
    reaches FIT_THRESHOLD goes to found.json and is marked seen as "found"."""
    day = deps.today.isoformat()
    live = not deps.settings.dry_run
    found = _found.load(deps.settings.found) if live else {}
    for cand, ev in sorted(scored, key=lambda ce: -ce[1].score):
        base = dict(company=cand.company, title=cand.title, url=cand.url, score=ev.score, ats=detect_ats(cand.url))
        if ev.veto == "fail":
            tally["vetoed"] += 1
            reasons[_found.short_reason(ev.veto_reason)] += 1
            outcomes.append(Outcome(status="dropped", reason=_clip(f"veto: {ev.veto_reason}"), **base))
            outcome = "drop"
        elif not ev.eligible:
            tally["ineligible"] += 1
            reasons[_found.short_reason(ev.ineligible_reason)] += 1
            outcomes.append(Outcome(status="dropped", reason=_clip(f"ineligible: {ev.ineligible_reason}"), **base))
            outcome = "drop"
        elif ev.score < _paths.FIT_THRESHOLD:
            tally["below_threshold"] += 1
            outcomes.append(Outcome(status="below_threshold", reason=f"fit {ev.score}", **base))
            outcome = "below_threshold"
        else:
            tally["found"] += 1
            key = _slug(cand)
            if key not in found:                       # never overwrite a job already recorded
                found[key] = _found.record(key, cand, ev, day)
            outcomes.append(Outcome(status="found", reason=_clip(ev.summary), folder=key, **base))
            outcome = "found"
        if live:
            _bookkeeping(lambda: _seen(deps, cand, ev, outcome))
    if live:
        note = _bookkeeping(lambda: _found.save(deps.settings.found, found))
        note += _bookkeeping(deps.seen.save)
        if note:
            outcomes.append(Outcome(status="error", reason="found.json / seen.json save failed" + note,
                                    company="(bookkeeping)", title="", url=""))


def _scan_counts(scrape_stats, candidates) -> tuple:
    """(scanned, new) for the stats file: the scrape's own counts when run.py passes them, else the candidate list."""
    s = scrape_stats or {}
    new = s.get("new", len(candidates))
    keys = ("simplify", "ats_boards", "sweep", "workday", "usajobs")
    scanned = sum(s.get(k, 0) for k in keys) if any(k in s for k in keys) else new
    return int(scanned), int(new)


def run_all(deps, candidates, scrape_stats: dict | None = None) -> list:
    """Batches: evaluate a batch in parallel, draft its qualifiers in parallel, then submit them one at a time
    (best score first within the batch), so applications go out steadily through a long run.
    With paths.SEARCH_ONLY the draft/submit steps are skipped: qualifiers are recorded in found.json instead."""
    outcomes, scored_all = [], []
    tally = {"vetoed": 0, "ineligible": 0, "below_threshold": 0, "found": 0}
    reasons = Counter()
    for cand in candidates[EVAL_CAP:]:
        outcomes.append(Outcome(status="deferred", reason=f"evaluation cap {EVAL_CAP} reached", company=cand.company,
                                title=cand.title, url=cand.url, ats=detect_ats(cand.url)))
    todo = candidates[:EVAL_CAP]
    for start in range(0, len(todo), BATCH_SIZE):
        scored = []
        _evaluate_batch(deps, todo[start:start + BATCH_SIZE], outcomes, scored)
        scored_all += scored
        _bookkeeping(lambda: _write_evaluations(deps, scored_all))
        if _paths.SEARCH_ONLY:
            _search_only(deps, scored, outcomes, tally, reasons)
            continue
        ranked = sorted(scored, key=lambda ce: -ce[1].score)
        if not deps.browser_dead:
            _predraft(deps, ranked)
        _process(deps, ranked, outcomes)
    if _paths.SEARCH_ONLY and not deps.settings.dry_run:
        scanned, new = _scan_counts(scrape_stats, candidates)
        n = lambda s: sum(1 for o in outcomes if o.status == s)  # noqa: E731
        run = {"scanned": scanned, "new": new, "evaluated": len(scored_all), "deferred": n("deferred"),
               "errors": n("error"), **tally}
        _bookkeeping(lambda: _found.write_stats(deps.settings, deps.today.isoformat(), run, reasons))
    return outcomes


def _process(deps, ranked, outcomes) -> None:
    for cand, ev in ranked:
        if deps.browser_dead:
            outcomes.append(Outcome(status="deferred", reason="browser unavailable", score=ev.score,
                                    company=cand.company, title=cand.title, url=cand.url, ats=detect_ats(cand.url)))
            continue
        try:
            outcomes.append(process_job(deps, cand, ev))
        except Exception as e:  # noqa: BLE001 - never lose the digest to one job's bookkeeping failure
            note = _bookkeeping(lambda: _seen_error(deps, cand))
            outcomes.append(Outcome(status="error", reason=_clip(f"{type(e).__name__}: {e}") + note, score=ev.score,
                                    company=cand.company, title=cand.title, url=cand.url,
                                    ats=detect_ats(cand.url)))
        note = _bookkeeping(deps.seen.save)       # saved per job; a failure is noted, the run goes on
        if note:
            outcomes[-1].reason += note.replace("bookkeeping failed", "seen.json save failed")
