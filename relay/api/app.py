"""REST API (Flask). Thin: validation + serialisation; behaviour lives in engine/."""
from __future__ import annotations

import hmac
import json
import logging
import os
import secrets
import threading

from flask import Flask, Response, jsonify, request, send_from_directory

from .. import definition, queue, store
from ..ai.provider import make_provider
from ..config import Settings
from ..db import Database
from ..engine import runs as run_service
from ..engine.executor import FaultInjector, RunExecutor
from ..engine.worker import Worker
from ..errors import Conflict, NotFound, RelayError, Unauthorized, ValidationFailed
from ..util import new_id
from ..world import WorldClient

log = logging.getLogger("relay.api")
CONSOLE_DIR = os.path.join(os.path.dirname(os.path.dirname(__file__)), "console")
OPEN_PATHS = ("/health", "/console", "/hooks/", "/samples")


# ----------------------------------------------------------------- serializers
def workflow_json(wf: dict, *, reveal_secret: bool = True) -> dict:
    secret = wf["webhook_secret"]
    return {"id": wf["id"], "name": wf["name"], "description": wf["description"], "status": wf["status"],
            "version": wf["version"], "definition": wf["definition"],
            "webhookSecret": secret if reveal_secret else secret[:4] + "…",
            "webhookUrl": f"/hooks/{wf['id']}",
            "createdAt": wf["created_at"], "updatedAt": wf["updated_at"], "publishedAt": wf["published_at"]}


def step_json(s: dict) -> dict:
    return {"seq": s["seq"], "nodeId": s["node_id"], "nodeType": s["node_type"], "status": s["status"],
            "attempts": s["attempts"], "resolvedInput": s["resolved_input"], "output": s["output"],
            "error": s["error"], "errorCode": s["error_code"], "nextNode": s["next_node"],
            "idempotencyKey": s["idempotency_key"], "attemptLog": s["attempt_log"], "flags": s["flags"],
            "tokens": {"prompt": s["prompt_tokens"], "completion": s["completion_tokens"]},
            "startedAt": s["started_at"], "finishedAt": s["finished_at"], "durationMs": s["duration_ms"]}


def run_json(run: dict, steps: list[dict] | None = None) -> dict:
    out = {"id": run["id"], "workflowId": run["workflow_id"], "status": run["status"],
           "triggerType": run["trigger_type"], "trigger": run["trigger"], "currentNode": run["current_node"],
           "stepCount": run["step_count"], "maxSteps": run["snapshot"]["limits"]["max_steps"],
           "error": run["error"], "errorCode": run["error_code"], "createdAt": run["created_at"],
           "startedAt": run["started_at"], "finishedAt": run["finished_at"]}
    if steps is not None:
        out["steps"] = [step_json(s) for s in steps]
        out["tokens"] = {"prompt": sum(s["prompt_tokens"] for s in steps),
                         "completion": sum(s["completion_tokens"] for s in steps)}
        out["definitionSnapshot"] = run["snapshot"]
    return out


def approval_json(a: dict) -> dict:
    return {"id": a["id"], "runId": a["run_id"], "nodeId": a["node_id"], "status": a["status"],
            "title": a["title"], "context": a["context"], "requestedAt": a["requested_at"],
            "decidedAt": a["decided_at"], "decidedBy": a["decided_by"], "comment": a["comment"]}


# ------------------------------------------------------------------- app factory
def create_app(settings: Settings | None = None, *, db=None, world=None, ai=None) -> Flask:
    settings = settings or Settings.from_env()
    db = db or Database(settings.db_path)
    app = Flask(__name__)
    app.config.update(SETTINGS=settings, DB=db, JSON_SORT_KEYS=False, MAX_CONTENT_LENGTH=settings.max_payload_bytes)
    if settings.catalog_path:
        definition.apply_catalog_file(settings.catalog_path)

    if settings.embedded_worker:
        w = world or WorldClient(settings.world_url, settings.world_timeout)
        executor = RunExecutor(db, settings, w, ai or make_provider(settings),
                               FaultInjector(settings.fault_inject, marker=settings.db_path + ".fault_fired"))
        threading.Thread(target=Worker(db, settings, executor).run_forever, args=(threading.Event(),),
                         daemon=True, name="embedded-worker").start()

    # ---------------------------------------------------------------- plumbing
    @app.before_request
    def authenticate():
        if not settings.demo_token or request.path == "/" or request.path.startswith(OPEN_PATHS):
            return None
        supplied = (request.headers.get("Authorization", "").removeprefix("Bearer ").strip()
                    or request.headers.get("X-API-Key", "") or request.headers.get("X-Demo-Token", ""))
        if not hmac.compare_digest(supplied, settings.demo_token):
            raise Unauthorized("Missing or invalid demo token (Authorization: Bearer <token>)")

    @app.errorhandler(RelayError)
    def relay_error(e: RelayError):
        body = {"error": {"code": e.code, "message": e.message}}
        if e.details is not None:
            body["error"]["details"] = e.details
        return jsonify(body), e.status

    @app.errorhandler(404)
    def not_found(_):
        return jsonify({"error": {"code": "NOT_FOUND", "message": "Route not found"}}), 404

    @app.errorhandler(405)
    def not_allowed(_):
        return jsonify({"error": {"code": "METHOD_NOT_ALLOWED", "message": "Method not allowed"}}), 405

    @app.errorhandler(413)
    def too_big(_):
        return jsonify({"error": {"code": "PAYLOAD_TOO_LARGE", "message": "Request body too large"}}), 413

    @app.errorhandler(Exception)
    def crash(e):
        log.exception("unhandled error")
        return jsonify({"error": {"code": "INTERNAL_ERROR", "message": "Internal server error"}}), 500

    def json_body(required: bool = True):
        data = request.get_json(silent=True)
        if data is None and required:
            raise RelayError("Request body must be valid JSON", code="INVALID_JSON")
        return data

    def get_wf(wf_id: str) -> dict:
        wf = store.get_workflow(db.conn(), wf_id)
        if wf is None:
            raise NotFound(f"Workflow '{wf_id}' not found")
        return wf

    def check_report(raw_definition) -> dict:
        report = definition.validate(raw_definition)
        if report["errors"]:
            raise ValidationFailed("Workflow definition is invalid", details=report)
        return report

    # --------------------------------------------------------------- workflows
    @app.post("/workflows")
    def create_workflow():
        body = json_body()
        if not isinstance(body, dict) or not body.get("name"):
            raise RelayError("'name' is required", code="INVALID_REQUEST")
        raw_def = body.get("definition")
        if raw_def is None and "nodes" in body:
            raw_def = {k: body[k] for k in ("start", "nodes", "limits") if k in body}
        if not isinstance(raw_def, dict):
            raise RelayError("'definition' (object with 'nodes') is required", code="INVALID_REQUEST")
        wf_id = body.get("id") or new_id("wf")
        secret = body.get("webhookSecret") or body.get("webhook_secret") or body.get("secret") or "whsec_" + secrets.token_hex(12)
        with db.tx() as c:
            if store.get_workflow(c, wf_id):
                raise Conflict(f"Workflow '{wf_id}' already exists")
            wf = store.insert_workflow(c, id=wf_id, name=body["name"], description=body.get("description", ""),
                                       definition=raw_def, webhook_secret=secret)
        return jsonify(workflow_json(wf)), 201

    @app.get("/workflows")
    def list_workflows():
        items = store.list_workflows(db.conn(), request.args.get("status"))
        return jsonify({"workflows": [workflow_json(w, reveal_secret=False) for w in items]})

    @app.get("/workflows/<wf_id>")
    def read_workflow(wf_id):
        return jsonify(workflow_json(get_wf(wf_id)))

    @app.route("/workflows/<wf_id>", methods=["PUT", "PATCH"])
    def update_workflow(wf_id):
        body = json_body()
        with db.tx() as c:
            wf = store.get_workflow(c, wf_id)
            if wf is None:
                raise NotFound(f"Workflow '{wf_id}' not found")
            if wf["status"] == "published":
                raise Conflict("Published workflows are frozen; clone it to create a new draft",
                               code="WORKFLOW_PUBLISHED")
            fields = {k: body[k] for k in ("name", "description", "definition") if k in body}
            if "definition" in fields and not isinstance(fields["definition"], dict):
                raise RelayError("'definition' must be an object", code="INVALID_REQUEST")
            wf = store.update_workflow(c, wf_id, **fields)
        return jsonify(workflow_json(wf))

    @app.post("/workflows/<wf_id>/validate")
    def validate_workflow(wf_id):
        report = definition.validate(get_wf(wf_id)["definition"])
        return jsonify({"valid": not report["errors"], **report})

    @app.post("/workflows/<wf_id>/publish")
    def publish_workflow(wf_id):
        with db.tx() as c:
            wf = store.get_workflow(c, wf_id)
            if wf is None:
                raise NotFound(f"Workflow '{wf_id}' not found")
            if wf["status"] == "published":
                return jsonify({**workflow_json(wf), "warnings": []})
            report = check_report(wf["definition"])
            wf = store.update_workflow(c, wf_id, status="published", version=wf["version"] + 1,
                                       published_at=__import__("relay.util", fromlist=["iso"]).iso())
        return jsonify({**workflow_json(wf), "warnings": report["warnings"]})

    @app.post("/workflows/<wf_id>/clone")
    def clone_workflow(wf_id):
        src = get_wf(wf_id)
        with db.tx() as c:
            wf = store.insert_workflow(c, id=new_id("wf"), name=src["name"] + " (copy)",
                                       description=src["description"], definition=src["definition"],
                                       webhook_secret="whsec_" + secrets.token_hex(12))
        return jsonify(workflow_json(wf)), 201

    # ---------------------------------------------------------------- triggers
    def trigger_response(run, created):
        status = 202 if created else 200
        return jsonify({"runId": run["id"], "id": run["id"], "status": run["status"],
                        "workflowId": run["workflow_id"], "deduplicated": not created}), status

    @app.post("/hooks/<wf_id>")
    def webhook(wf_id):
        wf = get_wf(wf_id)
        supplied = request.headers.get("X-Relay-Secret", "")
        if not supplied or not hmac.compare_digest(supplied, wf["webhook_secret"]):
            raise Unauthorized("Missing or invalid X-Relay-Secret")
        body = json_body()
        headers = {k: v for k, v in request.headers.items()
                   if k.lower() in ("content-type", "user-agent", "x-request-id")}
        key = request.headers.get("Idempotency-Key") or request.headers.get("X-Idempotency-Key")
        run, created = run_service.start_run(db, settings, wf, trigger_type="webhook", body=body,
                                             headers=headers, idempotency_key=key)
        return trigger_response(run, created)

    @app.post("/workflows/<wf_id>/trigger")
    def manual_trigger(wf_id):
        wf = get_wf(wf_id)
        body = json_body(required=False)
        body = {} if body is None else body
        key = request.headers.get("Idempotency-Key")
        if isinstance(body, dict):
            key = key or body.get("idempotencyKey")
            wrapper = {k for k in body if k != "idempotencyKey"}
            if len(wrapper) == 1 and next(iter(wrapper)) in ("payload", "body", "input"):
                body = body[next(iter(wrapper))]
            else:
                body = {k: v for k, v in body.items() if k != "idempotencyKey"}
        run, created = run_service.start_run(db, settings, wf, trigger_type="manual", body=body,
                                             headers={}, idempotency_key=key)
        return trigger_response(run, created)

    # -------------------------------------------------------------------- runs
    @app.get("/runs")
    def list_runs():
        wf_id = request.args.get("workflowId") or request.args.get("workflow_id")
        limit = min(int(request.args.get("limit", 100)), 500)
        items = store.list_runs(db.conn(), wf_id, request.args.get("status"), limit)
        return jsonify({"runs": [run_json(r) for r in items]})

    @app.get("/runs/<run_id>")
    def read_run(run_id):
        conn = db.conn()
        run = store.get_run(conn, run_id)
        if run is None:
            raise NotFound(f"Run '{run_id}' not found")
        return jsonify(run_json(run, store.list_steps(conn, run_id)))

    @app.post("/runs/<run_id>/cancel")
    def cancel(run_id):
        run = run_service.cancel_run(db, run_id)
        return jsonify(run_json(run))

    # --------------------------------------------------------------- approvals
    @app.get("/approvals")
    def list_approvals():
        items = store.list_approvals(db.conn(), request.args.get("status"), request.args.get("runId"))
        return jsonify({"approvals": [approval_json(a) for a in items]})

    @app.get("/approvals/<approval_id>")
    def read_approval(approval_id):
        a = store.get_approval(db.conn(), approval_id)
        if a is None:
            raise NotFound(f"Approval '{approval_id}' not found")
        return jsonify(approval_json(a))

    def decide(approval_id, decision):
        body = json_body(required=False) or {}
        by = body.get("decidedBy") or body.get("decided_by") or body.get("by") or "console-user"
        a = run_service.decide_approval(db, approval_id, decision, by, body.get("comment"))
        return jsonify(approval_json(a))

    app.add_url_rule("/approvals/<approval_id>/approve", "approve", lambda approval_id: decide(approval_id, "approve"), methods=["POST"])
    app.add_url_rule("/approvals/<approval_id>/reject", "reject", lambda approval_id: decide(approval_id, "reject"), methods=["POST"])

    # ------------------------------------------------------------ misc / console
    @app.get("/health")
    def health():
        return jsonify({"status": "ok", "queue": queue.depth(db.conn())})

    @app.get("/samples")
    def samples():
        path = os.path.join(os.path.dirname(os.path.dirname(CONSOLE_DIR)), "data", "sample_payloads.jsonl")
        items = []
        if os.path.exists(path):
            with open(path) as fh:
                items = [json.loads(line) for line in fh if line.strip()]
        return jsonify({"samples": items})

    @app.get("/")
    @app.get("/console")
    def console():
        return send_from_directory(CONSOLE_DIR, "index.html")

    return app
