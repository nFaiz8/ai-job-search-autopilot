"""What may be uploaded as the résumé / cover letter: a real PDF whose text layer carries the application email.
Checked when a draft is accepted and again right before upload. Anything unverifiable fails closed."""
import shutil
import subprocess
from pathlib import Path

from autopilot.paths import APPLY_EMAIL

BREW_PDFTOTEXT = "/opt/homebrew/bin/pdftotext"


class PdfTextUnavailable(Exception):
    pass


def pdftotext_path() -> str | None:
    return BREW_PDFTOTEXT if Path(BREW_PDFTOTEXT).is_file() else shutil.which("pdftotext")


def pdf_text(path) -> str:
    """The PDF's text layer via Poppler pdftotext. Raises PdfTextUnavailable if it cannot be read."""
    exe = pdftotext_path()
    if not exe:
        raise PdfTextUnavailable("pdftotext not found")
    try:
        proc = subprocess.run([exe, "-enc", "UTF-8", str(path), "-"], stdin=subprocess.DEVNULL,
                              capture_output=True, timeout=60)
    except (OSError, subprocess.SubprocessError) as e:
        raise PdfTextUnavailable(f"pdftotext failed: {type(e).__name__}") from e
    if proc.returncode != 0:
        raise PdfTextUnavailable(f"pdftotext exited {proc.returncode}")
    return proc.stdout.decode("utf-8", "replace")


def upload_problems(path, text_of=None) -> list:
    """[] when path is a regular (non-symlink) file that starts with %PDF- and whose text contains APPLY_EMAIL."""
    text_of = text_of or pdf_text
    p = Path(path)
    name = p.name
    try:
        if p.is_symlink() or not p.is_file():
            return [f"{name}: not a regular file"]
        with open(p, "rb") as f:
            head = f.read(5)
    except OSError as e:
        return [f"{name}: unreadable ({type(e).__name__})"]
    if head != b"%PDF-":
        return [f"{name}: not a PDF"]
    try:
        text = text_of(p)
    except Exception as e:  # noqa: BLE001 - an unreadable text layer is never uploaded
        return [f"{name}: text layer unreadable ({e})"]
    if not isinstance(text, str) or APPLY_EMAIL not in text:
        return [f"{name}: text layer does not contain {APPLY_EMAIL}"]
    return []
