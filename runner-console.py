#!/usr/bin/env python3
"""Live console for the runner in this folder: what it is doing, job by job, step by step.

Reads only local files: runner.log (loop and listener output) and _diag/Worker_*.log (one per job,
written by the runner). No GitHub token needed. Ctrl-C to quit.

    ./runner-console.py            follow (default)
    ./runner-console.py --once     print current state and exit
    ./runner-console.py --last     replay the most recent job and exit
"""
import glob, os, re, sys, time

DIR = os.path.dirname(os.path.abspath(__file__))
TTY = sys.stdout.isatty() and not os.environ.get("NO_COLOR")
def c(code, s): return f"\033[{code}m{s}\033[0m" if TTY else s
dim, bold, green, red, yellow, cyan = (lambda s, k=k: c(k, s) for k in ("2", "1", "32", "31", "33", "36"))

TS = re.compile(r"^\[(\d{4}-\d\d-\d\d) (\d\d:\d\d:\d\d)Z ")
KEYS = ("repository", "workflow", "run_number", "run_id", "event_name", "ref", "head_ref", "sha", "actor", "server_url")
RESULT_ICON = {"succeeded": green("✓"), "failed": red("✗"), "cancelled": yellow("⊘"), "skipped": dim("–")}
# runner.log lines the job view already covers in more detail
RUNNER_LOG_SKIP = re.compile(r"Running job: |completed with result: ")


def say(ts, text):
    print(f"{dim(ts or '        ')}  {text}", flush=True)


def secs(a, b):
    try:
        t = lambda s: sum(int(x) * m for x, m in zip(s.split(":"), (3600, 60, 1)))
        return (t(b) - t(a)) % 86400
    except Exception:
        return None


def dur(s):
    if s is None: return ""
    return f"{s}s" if s < 60 else f"{s // 60}m{s % 60:02d}s"


class Job:
    """Incremental parser for one Worker_*.log."""
    def __init__(self, path):
        self.path, self.pos, self.buf = path, 0, ""
        self.ctx, self.key, self.name = {}, None, None
        self.started = self.header_done = self.done = False
        self.t0 = self.ts = None
        self.step = self.step_t = None
        self.in_result, self.res = False, {}

    def header(self):
        if self.header_done: return
        self.header_done = True
        g = self.ctx
        ref = g.get("ref", "")
        m = re.match(r"refs/pull/(\d+)/", ref)
        where = (f"PR #{m.group(1)} ({g.get('head_ref') or '?'})" if m
                 else ref.removeprefix("refs/heads/").removeprefix("refs/tags/") or "?")
        say(self.t0, bold(cyan(f"▶ JOB {self.name or '?'}")) +
            f"  {g.get('workflow', '?')} #{g.get('run_number', '?')}  ·  {g.get('event_name', '?')}  ·  "
            f"{where} @{g.get('sha', '')[:7]}  ·  by {g.get('actor', '?')}")
        if g.get("run_id") and g.get("repository"):
            say(None, dim(f"  {g.get('server_url', 'https://github.com')}/{g['repository']}/actions/runs/{g['run_id']}"))

    def feed(self, line):
        m = TS.match(line)
        if m:
            self.ts = m.group(2)
            if self.t0 is None: self.t0 = self.ts
        if not self.header_done:
            k = re.search(r'"k": "(\w+)"', line)
            if k: self.key = k.group(1); return
            v = re.search(r'"v": "(.*)"', line)
            if v and self.key in KEYS and self.key not in self.ctx: self.ctx[self.key] = v.group(1)
            if v: self.key = None
            n = re.search(r'"jobDisplayName": "(.*)"', line)
            if n and not self.name: self.name = n.group(1)
        if "Processing step: DisplayName=" in line:
            self.header()
            found = re.search(r"DisplayName='(.*)'", line)
            if not found:
                return
            self.step = found.group(1)
            self.step_t = self.ts
            say(self.ts, f"  ▸ {self.step}")
        elif "StepsRunner] Step result:" in line:
            self.in_result, self.res = True, {}
        elif self.in_result:
            for f in ("result", "executionTimeInSeconds"):
                r = re.search(rf'"{f}": "?([^",]*)"?,?$', line.strip())
                if r: self.res[f] = r.group(1)
            st = line.strip()
            if st.startswith('"errorMessages": [') and not st.startswith('"errorMessages": []'):
                self.res["errors"], self.in_errors = [], True
            elif getattr(self, "in_errors", False):
                if st.startswith("]"): self.in_errors = False
                else: self.res["errors"].append(st.rstrip(",").strip('"'))
            if line.startswith("}"):
                self.in_result = False
                res = self.res.get("result", "?").lower()
                et = self.res.get("executionTimeInSeconds", "")
                took = int(et) if et.isdigit() else (secs(self.step_t, self.ts) if self.step_t else None)
                say(self.ts, f"  {RESULT_ICON.get(res, '?')} {self.step}  {dim(dur(took))}"
                    + ("" if res == "succeeded" else f"  {red(res) if res == 'failed' else res}"))
                for e in self.res.get("errors", [])[:5]:
                    say(None, red(f"      {e[:200]}"))
                if res == "failed": failed_output()
        elif "Job result after all job steps finish:" in line:
            self.header()
            r = line.rsplit(":", 1)[1].strip()
            col = green if r == "Succeeded" else red if r == "Failed" else yellow
            say(self.ts, bold(col(f"■ JOB {self.name or '?'}: {r}")) + f"  {dim(dur(secs(self.t0, self.ts)))}")
        elif "Worker] Job completed." in line:
            self.done = True

    def poll(self):
        try:
            with open(self.path, encoding="utf-8", errors="replace") as f:
                f.seek(self.pos); data = f.read(); self.pos = f.tell()
        except FileNotFoundError:
            return
        self.buf += data
        *lines, self.buf = self.buf.split("\n")
        for l in lines: self.feed(l)


def _mtime(path):
    try:
        return os.path.getmtime(path)
    except OSError:
        return -1


def failed_output(n=12):
    """Last lines of the newest step log page (best effort: pages are uploaded and removed)."""
    pages = sorted(glob.glob(os.path.join(DIR, "_diag/pages/*.log")), key=_mtime)
    for p in reversed(pages):
        try: lines = open(p, encoding="utf-8-sig", errors="replace").read().splitlines()
        except OSError: continue
        if lines and "Current runner version" in lines[0]: continue  # job-level page, not a step
        strip = lambda s: re.sub(r"\x1b\[[0-9;]*m", "", re.sub(r"^\S+Z ", "", s))
        for l in lines[-n:]: say(None, dim(f"      │ {strip(l)[:200]}"))
        return


def newest_worker():
    w = sorted(glob.glob(os.path.join(DIR, "_diag/Worker_*.log")))
    return w[-1] if w else None


def proc_running(name):
    """True if this folder's bin/<name> is running (argv0, not any cmdline that mentions it)."""
    exe = os.path.realpath(os.path.join(DIR, "bin", name))
    for p in glob.glob("/proc/[0-9]*/cmdline"):
        try:
            with open(p, "rb") as f:
                argv0 = f.read().split(b"\0", 1)[0].decode(errors="replace")
        except OSError:
            continue
        if argv0 and os.path.realpath(argv0) == exe:
            return True
    return False


def worker_running():
    return proc_running("Runner.Worker")


def status_header():
    env = {}
    try:
        for l in open(os.path.join(DIR, "runner.env")):
            m = re.match(r"^\s*(\w+)=\"?([^\"#]*?)\"?\s*(#.*)?$", l)
            if m: env[m.group(1)] = m.group(2)
    except OSError: pass
    state = green("listener running") if proc_running("Runner.Listener") else red("listener NOT running")
    print(bold(f"== GitHub runner {env.get('RUNNER_NAME', '?')} for {env.get('GITHUB_REPO', '?')}: ") + state, flush=True)
    print(dim(f"   {DIR}   (Ctrl-C for the shell; again: {DIR}/runner-console.py)"), flush=True)


def main():
    once = "--once" in sys.argv
    status_header()
    if "--last" in sys.argv:
        w = newest_worker()
        if w: Job(w).poll()
        else: print("no job has run yet")
        return
    rl_path = os.path.join(DIR, "runner.log")
    # Recent runner.log context
    try:
        with open(rl_path, errors="replace") as f: lines = f.read().splitlines()
        rl_pos = os.path.getsize(rl_path)
    except OSError:
        lines, rl_pos = [], 0
    for l in [l for l in lines if l.strip() and not RUNNER_LOG_SKIP.search(l)][-6:]:
        say(None, dim(l))
    # The newest job: replay it if it's still running, else one summary line
    job, w = None, newest_worker()
    if w:
        job = Job(w)
        if worker_running():
            job.poll()
        else:
            last = [l for l in lines if "completed with result" in l]
            if last: say(None, dim("last job: " + last[-1].split(": ", 1)[1]))
            try:
                job.pos = os.path.getsize(w)
            except OSError:
                job.pos = 0
            job.done = True
    if once: return
    while True:
        try:
            if os.path.getsize(rl_path) < rl_pos: rl_pos = 0  # truncated
            with open(rl_path, errors="replace") as f:
                f.seek(rl_pos); new = f.read(); rl_pos = f.tell()
            for l in new.splitlines():
                if l.strip() and not RUNNER_LOG_SKIP.search(l): say(None, dim(l))
        except OSError:
            pass
        w = newest_worker()
        if w and (job is None or w != job.path):
            job = Job(w)
        if job: job.poll()
        time.sleep(0.5)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print()
