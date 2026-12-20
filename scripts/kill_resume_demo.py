#!/usr/bin/env python3
"""Live kill-and-resume drill + duplicate-effect check (starts its own processes).

  --drill fault    worker kills ITSELF (exit 137) right after a side effect succeeded but before it
                   was recorded: the worst-case crash window, deterministic.
  --drill sigkill  we kill -9 the worker mid-run (during the durable delay / between steps).
Both then start a fresh worker, wait for the run, and verify every idempotency key was executed once.
Writes reports/verification_report.md."""
import argparse, json, os, signal, subprocess, sys, tempfile, time, urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
P = argparse.ArgumentParser()
P.add_argument("--drill", choices=["fault", "sigkill", "both"], default="both")
P.add_argument("--report", default=os.path.join(ROOT, "reports", "verification_report.md"))
A = P.parse_args()
API, WORLD, TOKEN = "http://127.0.0.1:8181", "http://127.0.0.1:9281", "demo-token"
LOG = []


def say(msg):
    print(msg); LOG.append(msg)


def call(method, url, body=None, headers=None):
    h = {"Content-Type": "application/json", "Authorization": "Bearer " + TOKEN, **(headers or {})}
    req = urllib.request.Request(url, json.dumps(body).encode() if body is not None else None, h, method=method)
    with urllib.request.urlopen(req, timeout=10) as r:
        return json.loads(r.read() or b"null")


def spawn(args, env):
    return subprocess.Popen([sys.executable, *args], cwd=ROOT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def wait_http(url, timeout=15):
    end = time.time() + timeout
    while time.time() < end:
        try:
            urllib.request.urlopen(url, timeout=1); return
        except Exception:
            time.sleep(0.2)
    raise SystemExit(f"timeout waiting for {url}")


def wait_run(run_id, statuses, timeout=40):
    end = time.time() + timeout
    while time.time() < end:
        r = call("GET", f"{API}/runs/{run_id}")
        if r["status"] in statuses:
            return r
        time.sleep(0.3)
    return r


def drill(name):
    tmp = tempfile.mkdtemp()
    env = {**os.environ, "RELAY_DB": os.path.join(tmp, "relay.db"), "RELAY_WORLD_URL": WORLD, "RELAY_PORT": "8181",
           "RELAY_LEASE_SECONDS": "3", "RELAY_POLL_INTERVAL": "0.2", "PYTHONPATH": ROOT}
    procs = []
    try:
        subprocess.run([sys.executable, "-m", "relay", "seed"], cwd=ROOT, env=env, check=True, stdout=subprocess.DEVNULL)
        procs.append(spawn(["devtools/mock_world.py", "--port", "9281"], env)); wait_http(WORLD + "/health")
        procs.append(spawn(["-m", "relay", "serve"], env)); wait_http(API + "/health")
        fault_env = {**env, "RELAY_FAULT_INJECT": "after_effect:notify_received"} if name == "fault" else env
        worker = spawn(["-m", "relay", "worker"], fault_env)
        say(f"\n### Drill: {name}\n")
        run = call("POST", f"{API}/workflows/wf_slow_fulfillment/trigger", {"payload": {"order_id": "ord_2003"}})
        rid = run["runId"]; say(f"- triggered run `{rid}` (email -> 3s durable delay -> chat)")
        if name == "fault":
            worker.wait(timeout=20)
            say(f"- worker exited by itself with code **{worker.returncode}** right after the email effect, before recording it")
        else:
            end = time.time() + 20
            while time.time() < end:
                steps = call("GET", f"{API}/runs/{rid}")["steps"]
                if any(s["nodeId"] == "warehouse_delay" and s["status"] == "waiting" for s in steps):
                    break
                time.sleep(0.1)
            os.kill(worker.pid, signal.SIGKILL); worker.wait()
            say(f"- sent **SIGKILL** to worker pid {worker.pid} while the run was mid-flight")
        r = call("GET", f"{API}/runs/{rid}")
        say(f"- run status after the crash: `{r['status']}` (steps persisted: {[ (s['nodeId'], s['status']) for s in r['steps']]})")
        procs.append(spawn(["-m", "relay", "worker"], env))
        say("- started a NEW worker (no fault injection); waiting for lease expiry + resume ...")
        final = wait_run(rid, ("succeeded", "failed", "cancelled"))
        say(f"- final run status: **{final['status']}**, steps: {[ (s['nodeId'], s['status'], 'attempts=%d' % s['attempts']) for s in final['steps']]}")
        entries = call("GET", f"{WORLD}/admin/ledger")["entries"]
        side = [e for e in entries if e["method"] == "POST" and e["idempotency_key"]]
        by_key = {}
        for e in side:
            d = by_key.setdefault(e["idempotency_key"], {"path": e["path"], "executed": 0, "replayed": 0})
            d["executed"] += int(e["executed"]); d["replayed"] += int(e["replayed"])
        say("\n| idempotency key | path | executed | replayed (deduped) |\n|---|---|---|---|")
        for k, d in by_key.items():
            say(f"| `{k}` | {d['path']} | {d['executed']} | {d['replayed']} |")
        dupes = [k for k, d in by_key.items() if d["executed"] > 1]
        ok = final["status"] == "succeeded" and not dupes and len(by_key) == 2 and all(d["executed"] == 1 for d in by_key.values())
        say(f"\n**Duplication check: {'PASS - every side effect executed exactly once' if ok else 'FAIL'}** (duplicates: {dupes or 'none'})")
        return ok
    finally:
        for p in procs:
            p.terminate()
        for p in procs:
            try: p.wait(timeout=3)
            except Exception: p.kill()


def main():
    names = ["fault", "sigkill"] if A.drill == "both" else [A.drill]
    results = [drill(n) for n in names]
    os.makedirs(os.path.dirname(A.report), exist_ok=True)
    header = f"# Relay verification report\n\nGenerated {time.strftime('%Y-%m-%d %H:%M:%S')} by `scripts/kill_resume_demo.py` (real processes, real SIGKILL / process exit, SQLite WAL, lease = 3s).\n"
    with open(A.report, "w") as fh:
        fh.write(header + "\n".join(LOG) + "\n")
    print(f"\nreport written to {A.report}")
    sys.exit(0 if all(results) else 1)


main()
