# How this runner was built

Notes on how this GitHub Actions self-hosted runner was set up inside a Docker `sbx` sandbox, what went
wrong along the way, and why it ended up as it is. For setup and day-to-day commands see `README.md`.
Placeholders: `<owner>/<repo>` is the repository served and `/path/to/runner` is the runner folder.
Settings live in `runner.env`.

## Final state

| | |
|---|---|
| Type | Standard persistent runner, repo-level, registered once; reused between jobs |
| Scope | One repository. On a personal account runners can't be shared between repos; organizations can |
| Labels | From `RUNNER_LABELS`, e.g. `self-hosted, linux, x64, sandbox, docker` → `runs-on: [self-hosted, sandbox]` |
| Version | 2.339.0, self-update disabled (`--disableupdate`) |
| Runs as | The sandbox user, with Docker available to jobs |
| Autostart | `/etc/sandbox-persistent.sh` block → `runner-start.sh` → `runner-loop.sh` → `run.sh` |
| Logs | `runner.log` (loop and listener output), `_diag/` (the runner's own logs) |
| Verified | A test workflow passed: checkout, no tokens in the job, job token honoured, Docker |

## How the sandbox shapes everything

Facts about the sandbox that drove the design. They're worth checking first if something breaks:

- **No init system.** PID 1 is `sh -c 'sleep infinity & wait'`. There is no systemd, so the runner's
  `svc.sh` can't be used. The only thing that reliably runs at sandbox start is the login shell `sbx`
  opens, plus any later shell.
- **`/etc/sandbox-persistent.sh` is sourced by every shell**: login shells via `/etc/profile.d` (including
  plain `sh`), interactive ones via `bash.bashrc`, and *every non-interactive bash* via `BASH_ENV`. That last
  one includes every bash script and every `run:` step of every job.
- **`/etc` itself isn't writable**, only that file is. Tools that write a temp file next to it and rename
  it, like `sed -i`, fail. The file has to be rewritten in place.
- **Persistent vs. not.** The workspace folder and `/etc/sandbox-persistent.sh` survive restarts.
  Packages installed with apt **do not**.
- **Outbound traffic goes through the sbx proxy** (`HTTPS_PROXY`). When the sandbox has a GitHub secret
  configured, the proxy adds credentials to github.com requests (see problem 2).
- **The workspace is the host's folder** (direct mode), so git operations can be run from the host with the
  host's SSH key. The sandbox doesn't need a key for this repo.
- **Jobs run as the same user and have Docker**, which is effectively root inside the sandbox.

## Timeline: problems and decisions

### 1. First version: ephemeral JIT runners
The first setup was a loop that called `POST /repos/<owner>/<repo>/actions/runners/generate-jitconfig` with the
sandbox's GitHub token. That gives a just-in-time, one-job runner, which then ran `run.sh` and repeated.
Its note said `config.sh` registration was "broken by the sandbox proxy". Nothing started it
automatically, so after a sandbox restart the runner simply wasn't running.

**Autostart decision:** with no init system, the runner is started from `/etc/sandbox-persistent.sh`.
`sbx` opens a login shell on start, so the runner comes up with the sandbox, and any later shell restarts
it if it died. See problem 7 for how that block has to be written.

### 2. The proxy turned every job into "the account owner"
Test from inside the sandbox: `curl https://api.github.com/user` with **no** token, and with a **made-up**
token, both returned the account owner's login. The sbx proxy *overwrites* the `Authorization` header on
github.com traffic with the sandbox's GitHub secret, whatever the client sent. Consequences for jobs:
- the workflow's `GITHUB_TOKEN` and its `permissions:` were silently replaced by the owner's full token;
- pushes and comments from jobs would appear as the owner and *would* trigger further workflows (risk of loops);
- any code a job runs gets the owner's access to every repo.

This also very likely explains the earlier "config.sh is broken by the proxy": registration sends a
`RemoteAuth <registration-token>` header, which the proxy would have overwritten. That wasn't verified
directly, but registration worked as soon as the secret was gone.

**Decision:** remove the GitHub secret from the sandbox. After that, the same request returns "Requires
authentication", so the proxy no longer adds credentials. For occasional GitHub API work from the sandbox,
the token first lived in `/etc/sandbox-persistent.sh`. That turned out badly: every shell loaded it, and its
value got printed into a log while debugging, so that token had to be replaced. Now it stays in an env file
on the host, outside the runner folder, and is handed to one session only:
`sbx exec -it --env-file ../token.env <sandbox-name> -- claude`. It's used explicitly, e.g.
`GH_TOKEN=$MY_ADMIN_TOKEN gh ...`, and its name is in `RUNNER_ENV_STRIP` (problem 5).

### 3. Runner crash loop: `libicu` missing
After a sandbox restart the listener died at startup with exit code 134:
`Couldn't find a valid ICU package installed on the system`. libicu had been installed with apt
earlier and was lost on the restart. The loop restarted it every 5 s, and **each iteration registered
a new JIT runner**: a dozen offline runners piled up on GitHub and had to be deleted.

**Decisions:**
- `DOTNET_SYSTEM_GLOBALIZATION_INVARIANT=1` instead of reinstalling libicu. It survives restarts and the
  runner doesn't need culture data. Note: jobs inherit it too. If a job ever needs real ICU (e.g. .NET
  culture-sensitive code), install `libicu*` in that job or unset the variable for that step.
- The loop waits 60 s instead of 5 s when the runner dies within its first minute.

### 4. Switching to a standard, persistent runner
The JIT design needs an admin-capable token **permanently**, to create a runner per job, and that
token would have been readable by jobs. A standard runner needs a token only once: a 1-hour
registration token, after which it authenticates with its own RSA key. So the standard setup was chosen.

- `config.sh` refuses to run: it checks `ldconfig` for libicu itself and exits. It's only a wrapper,
  so `register.sh` calls what it would have run: `source ./env.sh && ./bin/Runner.Listener configure ...`,
  with `DOTNET_SYSTEM_GLOBALIZATION_INVARIANT=1`.
- The registration token is passed as `ACTIONS_RUNNER_INPUT_TOKEN` (the runner reads any
  `ACTIONS_RUNNER_INPUT_<OPTION>` variable) instead of `--token`, so it doesn't show in `ps`.
- Flags: `--unattended --replace --disableupdate --work _work`. `--disableupdate` keeps the version fixed,
  because a self-update between restarts could break the hand-made setup; update deliberately instead.
- `svc.sh` is created by registration, not by the download. `register.sh` deletes it.
- Trade-off accepted: `_work/`, Docker images and anything a job leaves behind persist between jobs.
  Builds are faster, but jobs aren't isolated from each other. That's fine for one private repo.

### 5. Keeping tokens out of jobs
Tokens reach jobs in two ways. Anything in `/etc/sandbox-persistent.sh` reaches every `run:` step through
`BASH_ENV`. Anything in the environment of whoever starts the runner is inherited, e.g. a session started
with `sbx exec --env-file` that happens to restart the runner. So `runner-start.sh` starts the loop, and
`runner-loop.sh` starts `run.sh`, both without the variables in `RUNNER_ENV_STRIP` (default
`GH_TOKEN GITHUB_TOKEN BASH_ENV`, plus your own token's name). Verified: a test job saw none of them, and
after a restart from a session holding the token, neither the loop's nor the runner's
`/proc/<pid>/environ` contained it. `runner.env` is read with plain `.`, so its settings aren't exported
either.

**Limit of this:** it prevents accidental leaks (env dumps, tools picking up `GH_TOKEN`), not deliberate
ones. Jobs run as the same user with Docker, so a workflow can read any file in the sandbox and, while a
token-holding session runs, that session's environment via `/proc`. Hence: no token stored in the
sandbox, a session token only when needed (pausing the runner for sensitive work), and a fine-grained
token scoped to a single repo. The runner itself needs no token.

### 6. Testing the runner without touching `main`
A workflow file was pushed to a temporary branch with an `on: push: branches: [runner-test]` trigger, and
the branch was deleted afterwards. It ran on the runner (`runs-on: [self-hosted, sandbox]`) and checked
checkout, that no token variable was set, that the job's own `GITHUB_TOKEN` got 200 from the repo API, and
`docker run hello-world`. Watch out: workflows triggered `on: push` for every branch run for the test
branch too.

### 7. Making settings variables, and the autostart recursion
To make the repo reusable, the repo, runner name and labels moved to `runner.env`. The scripts find their
own folder, and PID and lock files moved from `/tmp` into the runner folder (`.loop.pid`, `.loop.lock`),
so several runner folders can coexist. The one absolute path left is written into
`/etc/sandbox-persistent.sh` by `install-autostart.sh`, on the machine itself.

Lessons from writing that block:
- **Recursion.** The first version of the generated block called `runner-start.sh` directly. That's a bash
  script, so it sourced `/etc/sandbox-persistent.sh` through `BASH_ENV`, ran the block, called
  `runner-start.sh` again, and so on: ~13,000 nested processes and every new shell hung. (The earlier
  hand-written block had avoided this by accident, with an exported "already checked" variable.)
  Fix: the block starts it as `BASH_ENV= runner-start.sh`. If you edit the block, keep that.
- **The block must parse in plain `sh`**, because login `sh` shells source the file too. The bash-only part
  is wrapped in `if [ -n "$BASH_VERSION" ]`, but dash still *parses* it, and `var=()` is a syntax error
  there. The block avoids `var=()`. Element assignments like `PROMPT_COMMAND[9]=...` are fine: dash parses
  them as a plain command word and never runs them.
- **The check costs nothing.** No fork when the runner is up: `read` the PID, `mapfile` the process's
  cmdline, match `runner-loop.sh`. Checking the cmdline also covers a PID left over from before a restart
  that now belongs to another process.
- **A hung background command can finish later.** After the recursion was fixed in the live file, a
  still-hung earlier `install-autostart.sh` completed and wrote the buggy block back. Fix the generator
  first, or make sure nothing old is still running.

### 8. Runner console in the `sbx run` terminal
The terminal `sbx run` opens was silent, so there was no way to see what the runner was doing without
opening `runner.log`, and `runner.log` alone only says "Running job: X" and "completed with result: Y".
Now the autostart block, in an interactive login shell (that terminal), starts `runner-console.py` once,
at the first prompt. Other shells, `sbx exec` sessions and nested shells don't (exported
`SGR_CONSOLE_SHOWN` guard). Ctrl-C returns to the shell. `.console-quiet` turns it off.

**Monitor and job are separate on purpose.** The runner is started detached (`setsid nohup`, own
session, parent PID 1, no terminal). The console is a read-only viewer of files. It was tested by starting
and interrupting it twice while another agent's job ran. The job carried on, and the `sbx run` shell even
went away without the runner noticing.

Where the details come from, all local and with no token:
- `_diag/Worker_<time>.log`, one per job: the job message (repository, workflow, run number/id, event,
  ref, sha, actor) as `"k"`/`"v"` pairs, then `Processing step: DisplayName='...'`, a `Step result:`
  telemetry block per step (result, `executionTimeInSeconds`, `errorMessages`), and
  `Job result after all job steps finish: ...`.
- `_diag/pages/*.log`: the live output of each step. It's written in 8 KB chunks and removed after upload,
  so it's only used to show the tail of a failed step, best effort.
- `runner.log`: loop and listener output. The loop, `runner-start.sh` and `runner-stop.sh` write start
  and stop lines.

Lessons:
- **Not while the startup files run.** Running `tail -F` from inside the startup files would block them,
  and Ctrl-C could abort the remaining login scripts. So it's hooked on the first prompt.
- **`~/.bashrc` overwrites `PROMPT_COMMAND`.** The DHI `.bashrc` assigns `PROMPT_COMMAND=__dhi_set_prompt`
  after the block has run, which silently dropped the first version of the hook. Since bash 5.1,
  `PROMPT_COMMAND` can be an array, and a plain assignment only replaces element 0. The hook lives in
  element 9, so it survives and runs after the DHI prompt function. It removes itself after its first run.
- **Testing without a terminal:** `script` isn't installed. A few lines of Python `pty.fork()` running
  `bash -l` and sending Ctrl-C reproduced the terminal well enough.

### 9. Smaller gotchas
- **`pkill -f runner-loop.sh` kills the shell that runs it** whenever that shell's command line contains
  the string, which is always the case for tools that run commands via `bash -c "..."`. Use `./runner-stop.sh`.
  `runner-start.sh` uses `setsid`, so the loop and the runner share a process group and stop together.
- **Stopped runners come back on the next shell.** To keep one stopped (e.g. to edit `runner-loop.sh`
  safely), `touch .autostart-disabled` first.
- **Log rotation:** `runner.log` is opened in append mode, so `: > runner.log` safely empties it while
  the runner runs. `_diag/` is rotated by the runner.

## If something breaks

| Symptom | Check |
|---|---|
| Runner offline after sandbox start | Open any shell (the hook starts it); `tail runner.log`; `ps -eo pid,args \| grep -E '[r]unner-loop\|[R]unner.Listener'`; is `.autostart-disabled` there? |
| `sbx run` terminal shows an old view (e.g. a plain log) after an update | That shell logged in before the update and keeps what it started with. Ctrl-C, then `./runner-console.py` |
| No log in the `sbx run` terminal | `.console-quiet` exists? `.autostart-disabled`? Is `PROMPT_COMMAND[9]` set right after login (`declare -p PROMPT_COMMAND`)? |
| Every shell hangs | The autostart block calls `runner-start.sh` without `BASH_ENV=`. Fix the file without a shell, then kill the `runner-start.sh` chain |
| `sh: Syntax error` when logging in | The autostart block contains bash-only syntax that dash can't parse |
| `runner not registered (no .runner)` in log | Registration files are gone → `./register.sh` |
| Exit code 134 / ICU message | `DOTNET_SYSTEM_GLOBALIZATION_INVARIANT=1` missing from the environment `run.sh` gets |
| Runner deleted on GitHub | Happens after ~14 days offline → re-register |
| Jobs suddenly act as the account owner | The sbx GitHub secret is back; check with `curl -s https://api.github.com/user` from a job (should say "Requires authentication") |
| Job queued forever | `runs-on` labels must all be on this runner, and the workflow must be in the repo it's registered to |
