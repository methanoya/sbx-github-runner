# sbx-github-runner

A GitHub Actions self-hosted runner that lives in a Docker `sbx` sandbox and starts on its own
whenever the sandbox starts. It's a standard, persistent runner: it's registered once, then
authenticates with its own key pair (`.runner`, `.credentials`, `.credentials_rsaparams`), so no
GitHub token is needed to run it.

This repo holds only the sandbox glue. The runner itself comes from GitHub's official download.
For how it was built, the problems along the way and why things are the way they are, see `SANDBOX.md`.

Placeholders used below: `<owner>/<repo>` is the repository the runner serves, and `/path/to/runner`
is the folder this repo is checked out in. Neither appears in any script. The scripts find their own
folder, and the repo and runner settings live in `runner.env`.

## Files

| File | Purpose |
|---|---|
| `runner.env.example` | Template for `runner.env` (not committed): repo, runner name, labels, variables stripped from jobs |
| `register.sh` | One-off registration with a registration token |
| `install-autostart.sh` | Adds the autostart block for this folder to `/etc/sandbox-persistent.sh` (`--remove` takes it out) |
| `runner-start.sh` | Starts `runner-loop.sh` in the background unless it's running (lock + `.loop.pid`) |
| `runner-stop.sh` | Stops the loop and the runner |
| `runner-loop.sh` | Runs `./run.sh` forever with a clean environment; backs off if it crashes right away |
| `runner-console.py` | Read-only live view: jobs, steps, results (`--last` replays the latest job, `--once` prints the state) |

## Create the sandbox (on the host)

One sandbox per runner. Its workspace is the runner folder, so the runner files, this repo and the
registration live on the host's disk and survive the sandbox being stopped or restarted.

**A. Get this repo** into the folder that will become the runner folder. Do this on the host, which has
your SSH key; the sandbox doesn't need one.

    git clone git@github.com:methanoya/sbx-github-runner.git /path/to/runner
    cd /path/to/runner

**B. Create and start the sandbox** from that folder:

    sbx run shell --kit sbx/claude-mixin:latest --name <sandbox-name>

- `shell` is the plain shell sandbox: bash, git, curl, gh, jq, Python, and a Docker engine that sbx starts
  for you, which is what jobs use.
- `--kit sbx/claude-mixin:latest` adds Claude Code. This setup was built with it, but the runner itself
  doesn't need it.
- `--name` is the sandbox's name, used by every other `sbx` command for it. A pattern like
  `github-runner-<owner>-<repo>` keeps several runners apart. Inside the sandbox it's `$SANDBOX_NAME`.
- The folder you run it from becomes the sandbox's workspace and is mounted **at the same path** inside
  (`$WORKSPACE_DIR`). Edits on either side show up on the other at once. Check with
  `[ -d /run/sandbox/source ] && echo clone mode || echo direct mode` inside: it should say `direct mode`.
- This terminal becomes the **runner console**. Once the runner is installed (step 5), every time this
  login shell starts it runs `runner-console.py` at the first prompt. You see each job as it happens:
  workflow, run number, event, branch or PR, commit, who triggered it, and a link to the run; every step
  with ✓/✗ and its duration; error messages and the last output lines of a failed step; and the job result.
  If a job is already running, it's replayed first. Ctrl-C gives you the shell; `./runner-console.py`
  brings it back. To turn this off: `touch /path/to/runner/.console-quiet`.
  The console starts once, when the terminal's shell logs in. A terminal opened before an update keeps
  showing the old view: Ctrl-C there and run `./runner-console.py`.
- **The console only watches; it doesn't run anything.** The runner runs detached in its own session,
  without a terminal. Quitting or restarting the console, or closing this terminal, doesn't affect it or a
  running job. Only stopping the sandbox stops the runner.
- To work in the sandbox from another host terminal without disturbing the console, run a command in it:
  `sbx exec -it <sandbox-name> -- bash`, or `-- claude`. Add `--env-file` to hand that one session a token
  (see [Tokens](#tokens)).

**C. Don't give the sandbox a GitHub secret.** If one was set with `sbx secret set github`, remove it:

    sbx secret rm github --sandbox <sandbox-name>

If you set it globally (without `--sandbox`), that one applies to new sandboxes too: remove it with the same
command without `--sandbox`, or keep it and remember to remove it per runner sandbox.
With a secret, the sbx proxy overwrites the login on
*every* github.com request, so jobs run as you and registration breaks (SANDBOX.md, problems 2 and 4).
To check, run this inside: `curl -s https://api.github.com/user | jq -r '.login // .message'`.
It must print `Requires authentication`.

**D. Allow the network traffic the runner needs.** Outbound traffic is filtered by sbx's network policy.
The runner and typical jobs need at least:

    github.com,api.github.com,codeload.github.com,*.actions.githubusercontent.com,objects.githubusercontent.com,release-assets.githubusercontent.com,*.blob.core.windows.net

These cover registration, picking up jobs, checkout, actions downloads, logs, artifacts and cache. Add
whatever your jobs pull from, e.g. a container registry or package mirrors. If a request is blocked, the
response is an HTTP 403 explaining why. Inspect and allow on the host:

    sbx policy log <sandbox-name>
    sbx policy allow network --sandbox <sandbox-name> <domain>[,<domain>...]

All the following steps run **inside the sandbox**, in `/path/to/runner`.

## Install the runner (inside the running sandbox)

**1. Get a registration token** (see [Tokens](#tokens)). It expires 1 hour after it's created.

**2. Configure.** Settings are read from `runner.env`, which isn't committed:

    cp runner.env.example runner.env
    $EDITOR runner.env        # GITHUB_REPO, RUNNER_NAME, RUNNER_LABELS, RUNNER_ENV_STRIP

**3. Add the runner package.** The checksum is the official one from the
[v2.339.0 release](https://github.com/actions/runner/releases/tag/v2.339.0).

    curl -fLO https://github.com/actions/runner/releases/download/v2.339.0/actions-runner-linux-x64-2.339.0.tar.gz \
      && echo "f0838d46be1acab720e7d01fdb60ff7b3b5b6c763c3de9d045aadfcbbb4a1599  actions-runner-linux-x64-2.339.0.tar.gz" | sha256sum -c \
      && tar xzf actions-runner-linux-x64-2.339.0.tar.gz && rm actions-runner-linux-x64-2.339.0.tar.gz \
      && rm -f run-helper.cmd.template    # Windows only

The archive contains none of this repo's files, so nothing gets overwritten, and `.gitignore` keeps it out of git.

**4. Register**

    ./register.sh <registration-token>

It registers with the settings from `runner.env`. The token reaches the runner through an environment
variable, not the runner's command line. `./register.sh <token>` itself still shows the token in `ps`
and in shell history while it runs. To avoid that, use `RUNNER_REG_TOKEN=<registration-token> ./register.sh`.

**5. Enable autostart.** This starts the runner now and whenever the sandbox starts:

    ./install-autostart.sh
    bash -c true      # any new shell starts the runner (or run ./runner-start.sh)

**6. Check**: `runner.log` should end with `Listening for Jobs`, and the runner should show as Idle under the
repo's Settings → Actions → Runners. Use it from a workflow in that repo with labels from `RUNNER_LABELS`, e.g.
`runs-on: [self-hosted, sandbox]`. SANDBOX.md, problem 6, shows how to test on a throwaway branch.

**7. Screen log.** Exit the sandbox and enter again by `sbx run --name <sandbox-name>`

## Tokens

| Token | Needed | Lifetime | Where it goes |
|---|---|---|---|
| Registration token | Yes, once per registration | 1 hour | Passed to `./register.sh`, never stored |
| Fine-grained personal access token | Optional, for GitHub API work from the sandbox | You choose | An env file on the host, passed to one session with `sbx exec --env-file` |
| sbx GitHub secret (`sbx secret set github`) | **No, don't set it** | | (see step C) |

Pushing this repo needs no token in the sandbox: push from the host with your SSH key.

### Registration token (required)

The runner needs this only to register. Afterwards it authenticates with its own key pair.

**In the browser:**
1. Open the repository the runner will serve, then **Settings → Actions → Runners**.
2. Click **New self-hosted runner** and pick **Linux**, **x64**.
3. Under **Configure**, the command `./config.sh --url ... --token XXXXX` contains it. Copy only the value
   after `--token`. Ignore the rest of that page: `config.sh` doesn't run in the sandbox, and the
   download is step 3 here.
4. Run `./register.sh <token>` within the hour.

You need admin rights on the repository to see that page.

**From a shell**, with a token that has the Administration permission (next section):

    REG=$(GH_TOKEN=$MY_ADMIN_TOKEN gh api -X POST repos/<owner>/<repo>/actions/runners/registration-token --jq .token)
    ./register.sh "$REG"

### Fine-grained personal access token (optional)

Useful when you want to call the GitHub API from inside the sandbox: getting registration tokens,
cleaning up runners, or letting an assistant in the sandbox open branches and check workflow runs. Make it as
narrow as possible, because **jobs can read it** (they run as the same user, with Docker).

1. GitHub → your avatar → **Settings → Developer settings → Personal access tokens → Fine-grained tokens →
   Generate new token**.
2. **Token name**: e.g. `sbx-runner-<repo>`. **Expiration**: as short as is practical (e.g. 30–90 days), and
   write the date down.
3. **Resource owner**: the account or organization that owns the repository. Organizations may need to
   approve fine-grained tokens first.
4. **Repository access**: **Only select repositories** → the runner's repository.
5. **Permissions → Repository permissions**:
   - **Administration: Read and write**: registration tokens and managing runners. This is the only one
     the runner setup needs.
   - Only if you want them: **Actions: Read and write** (view, re-run and cancel runs), **Contents: Read and write**
     (push branches), **Pull requests: Read and write**, **Workflows: Read and write** (push changes to
     `.github/workflows/`).
   - **Metadata: Read-only** is added automatically.
6. **Generate token** and copy it. It's shown only once.

Avoid classic tokens (`ghp_...`): they reach every repository you can access.

**Hand it to a session, don't store it in the sandbox.** Put it in an env file **on the host, outside the
runner folder**, so the sandbox can't see the file at all:

    # e.g. next to the runner folder: /path/to/token.env
    MY_ADMIN_TOKEN=github_pat_...

Then start the session that needs it with that file, from the runner folder:

    sbx exec -it --env-file ../token.env <sandbox-name> -- claude    # or: -- bash

The variable exists only in that session and the commands it runs, and is gone when the session ends.
Nothing is written into the sandbox, and new shells, the runner and the jobs don't get it:
`runner-start.sh` and `runner-loop.sh` remove every name in `RUNNER_ENV_STRIP`, so add yours there in
`runner.env`. That matters when that session restarts the runner, because the runner inherits that
session's environment. Use it explicitly: `GH_TOKEN=$MY_ADMIN_TOKEN gh api ...`. Don't name it `GH_TOKEN` or
`GITHUB_TOKEN`, or tools would pick it up on their own.

The remaining exposure: while that session runs, a job could read the session's environment through
`/proc` (same user). For anything sensitive, pause the runner first:
`touch .autostart-disabled; ./runner-stop.sh`, and afterwards `rm .autostart-disabled; ./runner-start.sh`.

Avoid putting a token in `/etc/sandbox-persistent.sh`. Every shell would load it, including every job
step through `BASH_ENV` unless stripped, and it shows up wherever shell variables get printed.

**Rotate or remove:** generate a new token, replace it in the env file, then delete the old token on GitHub
(the same Fine-grained tokens page → the token → **Delete**). If a token ever shows up in a log, chat
or commit, delete it right away. The runner doesn't use it, so removing it doesn't affect the runner.

## How it runs

`/etc/sandbox-persistent.sh` is sourced by every shell, including the login shell the sandbox opens on start.
The block `install-autostart.sh` adds there checks, in pure bash, whether `runner-loop.sh` is running for
this folder, and calls `runner-start.sh` if not. `runner-loop.sh` runs `./run.sh` and restarts it when it exits.
Log: `runner.log`.

In an interactive login shell, which is the terminal `sbx run` opens, the block also starts
`runner-console.py` once, at the first prompt (Ctrl-C for the shell; `touch .console-quiet` to turn it off).
Other shells, `sbx exec` sessions and nested shells don't do this. The console is separate from the runner:
it reads `runner.log` and the runner's per-job logs (`_diag/Worker_*.log`, `_diag/pages/`), needs no token,
and can be started anywhere, as often as you like, e.g. `./runner-console.py` in an `sbx exec` session.

Sandbox specifics:
- `DOTNET_SYSTEM_GLOBALIZATION_INVARIANT=1`: libicu is missing and apt installs don't survive restarts.
- The runner starts without the variables in `RUNNER_ENV_STRIP` (default `GH_TOKEN GITHUB_TOKEN BASH_ENV`).
  Add any token variable you pass in with `--env-file`. `BASH_ENV` must stay in the list, or every `run:` step
  would source `/etc/sandbox-persistent.sh`. Both the loop and the runner start without them.

## Stop / restart

    ./runner-stop.sh                          # the next shell command starts it again
    touch .autostart-disabled; ./runner-stop.sh   # keep it stopped; rm .autostart-disabled to re-enable
    ./runner-start.sh                         # start now

Don't use `pkill -f runner-loop.sh` from a shell whose command line contains that string: it kills itself.

## Re-registering

Needed if the runner was removed on GitHub (e.g. after 14+ days offline), or to change its name or labels:

    touch .autostart-disabled; ./runner-stop.sh
    rm -f .runner .credentials .credentials_rsaparams
    ./register.sh <registration-token>
    rm .autostart-disabled; ./runner-start.sh

## Updating the runner

Keep the runner from coming back in the middle of the replacement, then repeat step 3 with the new
version and its checksum, and start it again:

    touch .autostart-disabled; ./runner-stop.sh
    # step 3
    rm .autostart-disabled; ./runner-start.sh

The registration files are kept, so there's no need to register again. Self-update is off
(`--disableupdate`) on purpose.

## Moving the folder or removing everything

The path is only in `/etc/sandbox-persistent.sh`. After moving the folder, run `./install-autostart.sh` from
the new place, and remove the old block by hand or with `--remove` before moving. To uninstall, stop it
first or the next shell starts it again, including while `--remove` runs:

    touch .autostart-disabled; ./runner-stop.sh
    ./install-autostart.sh --remove

Then remove the runner on GitHub (Settings → Actions → Runners).
