"""Load seed workflows (published) into the database. Tolerant of a few file shapes
so the capstone pack's own seed file can be dropped into data/."""
from __future__ import annotations

import json

from . import definition, store
from .util import iso


def load_seeds(db, path: str) -> list[str]:
    with open(path) as fh:
        data = json.load(fh)
    items = data.get("workflows", data) if isinstance(data, dict) else data
    loaded = []
    for item in items:
        wf_id = item.get("id") or item.get("workflow_id")
        raw_def = item.get("definition") or {k: item[k] for k in ("start", "nodes", "limits") if k in item}
        report = definition.validate(raw_def)
        if report["errors"]:
            raise ValueError(f"seed {wf_id} invalid: {report['errors']}")
        secret = item.get("webhook_secret") or item.get("webhookSecret") or item.get("secret") or f"whsec_{wf_id}"
        with db.tx() as c:
            if store.get_workflow(c, wf_id):
                continue
            store.insert_workflow(c, id=wf_id, name=item.get("name", wf_id), description=item.get("description", ""),
                                  definition=raw_def, webhook_secret=secret)
            store.update_workflow(c, wf_id, status="published", version=1, published_at=iso())
        loaded.append(wf_id)
    return loaded
