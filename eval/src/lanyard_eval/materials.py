"""The files a case's email carries: committed samples, demo files, and run-time builds.

Run-time builds (the EICAR test file, the archive bomb, a password-protected PDF, a corrupt
PDF, an unsupported format, a HEIC photo, a roster with a formula cell) come from
`data/samples/generator/adversarial.py` and are never written to disk (rule 13).
"""

from __future__ import annotations

import pymupdf

from lanyard_eval.dataset import Attachment, CaseSpec
from lanyard_eval.stack import OutboundFile


def attachment_file(attachment: Attachment) -> OutboundFile:
    if attachment.build:
        from data.samples.generator.adversarial import BUILDERS

        if attachment.build not in BUILDERS:
            raise KeyError(f"no run-time builder {attachment.build!r}")
        name, data = BUILDERS[attachment.build]()
        return OutboundFile(attachment.filename or name, data)
    path = attachment.path()
    if path is None or not path.is_file():
        raise FileNotFoundError(
            f"{path} is missing; run `python -m data.samples.generator eval` to build the samples"
        )
    return OutboundFile(attachment.name(), path.read_bytes())


def case_files(case: CaseSpec, *, run_tag: str) -> list[OutboundFile]:
    if case.roster:
        from data.samples.generator.adversarial import roster_with_formula

        rows = case.expected.batch.rows if case.expected.batch else 3
        name, data = roster_with_formula(run_tag=run_tag, rows=rows)
        return [OutboundFile(name, data)]
    return [attachment_file(a) for a in case.email.attachments]


def committed_files(case: CaseSpec) -> list[OutboundFile]:
    """The case's committed samples and demo files (no run-time builds)."""
    return [attachment_file(a) for a in case.email.attachments if not a.build]


def page_texts(files: list[OutboundFile]) -> dict[str, list[str]]:
    """The text layer of each digital PDF, page by page (scans and photos have none)."""
    texts: dict[str, list[str]] = {}
    for file in files:
        if not file.data.startswith(b"%PDF"):
            continue
        try:
            with pymupdf.open(stream=file.data, filetype="pdf") as document:
                if document.needs_pass:
                    continue
                pages = [str(page.get_text()) for page in document]
        except (RuntimeError, ValueError):
            continue  # a corrupt sample: it has no text to compare with
        if any(p.strip() for p in pages):
            texts[file.filename] = pages
    return texts


__all__ = ["attachment_file", "case_files", "committed_files", "page_texts"]
