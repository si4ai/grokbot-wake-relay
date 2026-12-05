#!/usr/bin/env python3
"""Run a command detached; when it exits, POST a job_done event (stdlib only).

usage: notify_on_exit.py --job NAME --log PATH [--foreground] -- CMD [ARGS...]

Sends {"kind": "job_done", "id", "job", "exit_code", "log_path"} -- never log contents.
A signal-killed command reports 128+signum on POSIX (TERM -> 143), including when
the wrapper itself gets SIGTERM/SIGINT/SIGHUP (it forwards the signal, then reports).
On Windows the wrapper forwards with terminate() or kill() and reports the child's
status as the platform returns it (TerminateProcess is typically 1, not 143).
Target (env): NOTIFY_URL_FILE (file holding the relay /event URL or a bot webhook URL)
and optional NOTIFY_KEY_FILE (bearer key). Neither value is ever printed.
Retries: 5xx and network errors (NOTIFY_BACKOFF base, 4 tries). Other 4xx are not
retried, except a 400 whose body says "rate limit": that is the platform's temporary
run-rate rejection, retried over minutes (NOTIFY_RATE_BACKOFF base 15 s, 5 more tries).
Gaps: if the wrapper itself is SIGKILLed, or hard-killed with TerminateProcess,
nothing is sent.
"""
import argparse, json, os, random, signal, subprocess, sys, time, urllib.error, urllib.request, uuid

IS_WIN = sys.platform == "win32"


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None                    # 3xx is a failure: never resend the key


OPENER = urllib.request.build_opener(_NoRedirect)


def _read(path):
    with open(path) as f:
        return f.read().strip()


def _rate_limited(err):
    try:
        return err.code == 400 and b"rate limit" in err.read(4096).lower()
    except Exception:
        return False


def notify(payload, retries=4, backoff=1.0, rate_retries=5, rate_backoff=15.0):
    url_file = os.environ.get("NOTIFY_URL_FILE")
    if not url_file:
        print("notify_on_exit: NOTIFY_URL_FILE not set; not notifying", file=sys.stderr)
        return False
    headers = {"Content-Type": "application/json"}
    if os.environ.get("NOTIFY_KEY_FILE"):
        headers["Authorization"] = "Bearer " + _read(os.environ["NOTIFY_KEY_FILE"])
    data = json.dumps(payload).encode()
    attempt = rate_tries = 0
    while attempt < retries:
        try:
            req = urllib.request.Request(_read(url_file), data=data, headers=headers,
                                         method="POST")
            with OPENER.open(req, timeout=10) as r:
                if 200 <= r.status < 300:
                    return True
        except urllib.error.HTTPError as e:
            print(f"notify_on_exit: attempt {attempt + 1} got status {e.code}", file=sys.stderr)
            if _rate_limited(e) and rate_tries < rate_retries:
                time.sleep(rate_backoff * 2 ** rate_tries * random.uniform(0.5, 1.5))
                rate_tries += 1        # temporary: does not use up the normal budget
                continue
            if 400 <= e.code < 500:    # our request is wrong; retrying won't help
                return False
        except Exception as e:
            print(f"notify_on_exit: attempt {attempt + 1} failed ({type(e).__name__})",
                  file=sys.stderr)
        time.sleep(backoff * 2 ** attempt * random.uniform(0.5, 1.5))
        attempt += 1
    return False


def _handled_signals():
    """Signals the wrapper can catch and forward. SIGHUP is POSIX-only."""
    sigs = [signal.SIGTERM, signal.SIGINT]
    for name in ("SIGHUP", "SIGBREAK"):
        value = getattr(signal, name, None)
        if value is not None and value not in sigs:
            sigs.append(value)
    return tuple(sigs)


def _child_kwargs():
    """New process group on every platform, so a signal reaches the child."""
    if IS_WIN:
        flags = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        return {"stdin": subprocess.DEVNULL, "creationflags": flags} if flags else {"stdin": subprocess.DEVNULL}
    return {"stdin": subprocess.DEVNULL, "start_new_session": True}


def _detach_kwargs():
    """Re-exec the wrapper so the caller's wait can end."""
    if IS_WIN:
        flags = 0
        flags |= getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        flags |= getattr(subprocess, "DETACHED_PROCESS", 0)
        flags |= getattr(subprocess, "CREATE_NO_WINDOW", 0)
        kw = {"stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL}
        if flags:
            kw["creationflags"] = flags
        return kw
    return {"start_new_session": True, "stdin": subprocess.DEVNULL,
            "stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL}


def _stop_child(child, signum):
    """Forward a caught signal to the child. Windows has no killpg."""
    if child is None:
        return
    try:
        if IS_WIN:
            if signum in (signal.SIGTERM, signal.SIGINT, getattr(signal, "SIGBREAK", None)):
                child.terminate()
            else:
                child.kill()
        else:
            os.killpg(child.pid, signum)
    except (ProcessLookupError, OSError):
        pass


def run(job, log_path, cmd):
    child, early = None, []

    def forward(signum, _frame):
        if child is None:              # signal arrived before the child existed
            early.append(signum)
            return
        _stop_child(child, signum)
    for s in _handled_signals():
        signal.signal(s, forward)      # installed before the child starts

    with open(log_path, "ab") as log:
        child = subprocess.Popen(cmd, stdout=log, stderr=subprocess.STDOUT,
                                 **_child_kwargs())
    for signum in early:
        forward(signum, None)

    rc = child.wait()
    if rc < 0:                     # killed by a signal: shell convention 128+N
        rc = 128 - rc
    payload = {"kind": "job_done", "id": f"job-{job}-{uuid.uuid4().hex[:12]}",
               "job": job, "exit_code": rc, "log_path": os.path.abspath(log_path)}
    notify(payload, backoff=float(os.environ.get("NOTIFY_BACKOFF", 1.0)),
           rate_backoff=float(os.environ.get("NOTIFY_RATE_BACKOFF", 15.0)))
    return rc


def main(argv=None):
    p = argparse.ArgumentParser()
    p.add_argument("--job", required=True)
    p.add_argument("--log", required=True)
    p.add_argument("--foreground", action="store_true",
                   help="stay attached (default: detach and print the wrapper pid)")
    p.add_argument("cmd", nargs=argparse.REMAINDER)
    a = p.parse_args(argv)
    cmd = a.cmd[1:] if a.cmd[:1] == ["--"] else a.cmd
    if not cmd:
        p.error("missing command after --")
    if a.foreground:
        return run(a.job, a.log, cmd)
    # Detach: re-exec ourselves in a new session so the caller's run can end.
    me = [sys.executable, os.path.abspath(__file__), "--job", a.job, "--log", a.log,
          "--foreground", "--", *cmd]
    proc = subprocess.Popen(me, **_detach_kwargs())
    print(proc.pid)
    return 0


if __name__ == "__main__":
    sys.exit(main())
