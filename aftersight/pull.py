"""`aftersight pull`: a run from the database, written back as plain files.

The events are replayed through the same writers a local run uses, so a pulled
production run reads exactly like one recorded on this machine, and the
NAVIGATE.md recipes work on it unchanged.
"""

from __future__ import annotations

import shutil
from pathlib import Path

from aftersight import constants
from aftersight.db.schemas import Store
from aftersight.run import store as run_store
from aftersight.writers import analytics, outline
from aftersight.writers.blobs import BlobWriter
from aftersight.writers.trace import TraceWriter
from aftersight.writers.transcript import TranscriptWriter, attempt_banner


def pull_run(store: Store, run_id: str, root: Path, *, force: bool = False) -> Path:
    """Raises LookupError for an unknown run, ValueError for an id that is not a
    plain folder name, and FileExistsError rather than replace a run recorded on
    this machine (its artifacts and git details are not in the database)."""
    if not run_id or run_id in (".", "..") or Path(run_id).name != run_id:
        raise ValueError(f"not a run id: {run_id!r}")
    row = store.get_run(run_id)
    if row is None:
        raise LookupError(run_id)
    root = run_store.ensure_root(Path(root))
    run_dir = run_store.runs_dir(root) / run_id
    if run_dir.exists() and not force and \
            run_store.read_meta(run_dir).get("source") != "database":
        raise FileExistsError(run_dir)
    shutil.rmtree(run_dir, ignore_errors=True)

    blobs = BlobWriter(run_dir, constants.DEFAULT_BLOB_MAX_BYTES,
                       constants.DEFAULT_BLOB_PREVIEW_LINES)
    trace, transcript, attempt = TraceWriter(run_dir), None, None
    try:
        for event in store.read_events(run_id):
            if event.attempt != attempt:
                if transcript:
                    transcript.close()
                attempt = event.attempt
                # The recording process's pid is not stored; 0 marks a pulled run.
                transcript = TranscriptWriter(run_dir, attempt_banner(
                    attempt, event.datetime(), 0, event.seq - 1))
            for write in (blobs, transcript, trace):
                write(event)
    finally:
        trace.close()
        if transcript:
            transcript.close()

    run_store.write_meta(run_dir, {**row.to_dict(), "source": "database"})
    summary = analytics.write(run_dir)
    outline.write(run_dir, summary)
    run_store.update_index(root, summary)
    run_store.point(root / constants.LATEST_LINK, run_dir)
    return run_dir
