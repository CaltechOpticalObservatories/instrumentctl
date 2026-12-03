# instrumentctl

The operator command for an instrument whose daemons run as systemd template
units: deploy an instance, start and stop it, read its logs, and diagnose a
host that will not cooperate.

Nothing here is specific to one instrument. Each ships an `instrument.toml`
and a console script, and gets the same commands under its own name.

## What an instrument provides

An `instrument.toml`, shipped as package data:

```toml
[instrument]
name = "hispec"
ops_group = "hispec-ops"
env_prefix = "HISPEC"
```

and a console script that passes it:

```python
# src/hispec/cli/__init__.py
from importlib import resources
from pathlib import Path

from instrumentctl import run


def main(argv=None):
    config = resources.files(__package__).joinpath("instrument.toml")
    return run(config, repo_hint=Path(__file__).resolve().parents[3], argv=argv)
```

```toml
[project.scripts]
hispec = "hispec.cli:main"
```

`repo_hint` is where the instrument package lives. Under an editable install
that locates the checkout, which is what makes the deployed CLI follow a
`git pull`; from a wheel it has no instance files and the standard path wins.

## Configuration

Everything except `name` is optional. `instrument.toml.example` lists the
common keys with their defaults, ready to copy.

| key | default | what it does |
| --- | --- | --- |
| `name` | required | the command, the unit (`<name>@.service`), and the default paths below |
| `display_name` | `name` | the instrument's proper name, as it reads in `systemctl status` |
| `user` | `name` | the account the daemons run as |
| `ops_group` | `<name>-ops` | the group that may start, stop and deploy without a password |
| `env_prefix` | `NAME` | instance files set `<PREFIX>_DAEMON` and `_HOST`; a host overrides a path with `<PREFIX>_ETC_DIR`, `_VENV_DIR`, `_REPO_DIR`, `_LOGS_DIR` or `_EXTRA_DIR` |
| `paths.etc` | `/etc/<name>` | configs, instance files and `secrets.env` |
| `paths.venv` | `/opt/<name>/venv` | the interpreter the daemons run under |
| `paths.repo` | `/opt/<name>/app` | the checkout holding `daemons/` and `config/` |
| `paths.logs` | `/var/log/<name>` | the daemons' own log files |
| `paths.extra` | `/opt/<name>/extra` | host-local clones the installer builds an extra from instead of GitHub |
| `docs_url` | none | linked from `--help` |
| `secrets.key_suffix` | `_env` | a config key ending in this names the variable holding a credential |
| `help.example_instance` | `<instance>` | used in `--help`, where a real name beats a placeholder |
| `help.example_subsystem` | `<subsystem>` | likewise |
| `git.remote` | `origin` | where `hotfix` pushes and `update` fetches from |
| `git.base` | `main` | the branch hosts run, and hotfixes are reviewed into |
| `git.branch_prefix` | `hotfix/` | marks a branch `hotfix` made |
| `git.email_domain` | the hostname | operators commit as `<user>@<this>` |
| `legacy.unit` | none | a template unit an older version installed, reported by `doctor` |
| `legacy.polkit_rule` | none | likewise for its polkit rule |
| `dashboard.bind` | `127.0.0.1` | where the dashboard listens; `0.0.0.0` opens it to the network |
| `dashboard.port` | `8750` | likewise |

Which credentials a host needs is deliberately not configured. It is derived
from the deployed configs and from the daemon code that reads them, so it
cannot go stale the way a hand-written list does:

- every config key ending in `secrets.key_suffix` (`_env`) names a variable
  that instance needs;
- every daemon needs the broker login, whose variables the instrument's own
  `<name>.daemon` module names as `BROKER_USER_ENV` and `BROKER_PASSWORD_ENV`
  (e.g. `hispec.daemon`). An instrument without them has none to report.

## The deployment shape it assumes

An instance is a name with three files behind it: `<repo>/systemd/instances/
<name>.env` naming a daemon script and a config, `<repo>/config/<subsystem>/
<name>.yaml`, and their deployed copies under `/etc/<name>`. Deployed means the
`.env` is in `/etc/<name>/instances/`, which is what the template unit reads.
`<name> undeploy <instance>` reverses it: stop, drop from the boot set, and
remove both deployed files, refusing a config that differs from the repo unless
`--force`.

### Starting and stopping a daemon

The template unit sets `KillMode=mixed`: on stop, systemd sends SIGTERM to the
daemon only, then, once it exits or `TimeoutStopSec` (10 s) passes, SIGKILL
to every process of the unit still running. A daemon that runs a child
process (a frame grabber, say) can stop it in its own order this way, and a
crashed daemon still never leaves a child behind. systemd's other modes:

| `KillMode` | SIGTERM goes to | SIGKILL goes to | Use when |
|---|---|---|---|
| `mixed` (ours) | the daemon | every remaining process | the daemon manages its children |
| `control-group` (systemd's default) | every process of the unit | every remaining process | children may be stopped in any order; a child the daemon watches sees its stop as a crash |
| `process` | the daemon | the daemon | children must outlive the unit (they are left running) |
| `none` | nothing | nothing | stopping is left to `ExecStop=` (not recommended) |

For daemons without child processes `mixed` and `control-group` behave the
same.

A daemon still running when `TimeoutStopSec` passes is sent SIGABRT rather
than SIGKILL (`TimeoutStopFailureMode=abort`). The unit sets
`PYTHONFAULTHANDLER=1`, so Python then writes every thread's traceback, Python
and C, to the journal, and `<name> logs <instance>` shows where the stop hung.
The same traceback appears when a driver crashes in C. The host's crash handler
(apport or systemd-coredump) may also keep a core dump. The other modes:

| `TimeoutStopFailureMode` | After `TimeoutStopSec` | Use when |
|---|---|---|
| `abort` (ours) | SIGABRT and a traceback, then SIGKILL for what is left | a hung stop should say where it hung |
| `terminate` (systemd's default) or `kill` | SIGKILL | nothing needs to know why |

The unit is `Type=exec`: `<name> start` reports FAILED when the venv's python
cannot run at all (a missing venv, a missing user). A daemon that starts and
then exits on a bad config is reported started under any type; `<name>
status` shows it. The other types:

| `Type` | Start counts as done | Use when |
|---|---|---|
| `exec` (ours) | once the daemon's python is running | the daemon has no way to say it is ready |
| `simple` | as soon as systemd forks, so a missing python still reads as started | never, now that `exec` exists |
| `notify` | when the daemon sends `READY=1` (sd_notify) | the daemon can say its hardware is connected; libby does not send it yet |
| `forking`, `oneshot`, `dbus`, `idle` | | not for these daemons |

To change any of these for one instance, `sudo systemctl edit
<name>@<instance>` and add the setting under `[Service]`; `systemctl show -p
<Setting> <name>@<instance>` shows what applies.

## Hotfixes

An operator who has to change the code at night should not need to know the
GitHub process. They edit the checkout, restart what uses it, and run:

```bash
<name> hotfix "ADC hangs after power cycle"
```

which shows what changed, asks, commits it in their name to a branch such as
`hotfix/2026-10-15-<host>-adc-hangs-after-power-cycle`, pushes it, and opens a
pull request against `main`. The host keeps running the fix. Once a developer
merges it, `<name> update` returns the host to `main`; until then it refuses,
so a fix is never dropped by accident. On `main`, `update` just pulls.

- `<name> hotfix`, with no description, lists unsaved edits.
- `<name> hotfix --undo` puts edited files back as committed.
- `<name> hotfix --push` retries a push or pull request that failed.
- `<name> update --abandon` leaves an unmerged hotfix a developer rejected;
  the branch stays, here and on GitHub.
- `doctor` warns when a host is on a hotfix branch, has commits GitHub does
  not, or has edits nobody saved.

Pushing uses one token, so operators need no GitHub account. Make a
fine-grained personal access token limited to the instrument's repository, with
Contents and Pull requests read and write, and put it alone in
`/etc/<name>/github-token`. `install` makes that file root-owned and readable
by the ops group, which means every operator, and the daemon account, can read
it: scope it to the one repository, and protect `main` so that it needs a
reviewed pull request. Fine-grained tokens expire, at most a year out, and
`doctor` cannot tell an expired one from a good one, so put the date in a
calendar.

### Submodules

An edit inside a submodule, such as a driver, is committed on a hotfix branch
in the submodule and sent as a pull request to the submodule's own repository,
against the branch `.gitmodules` names (default `main`). The checkout's
pointer to the submodule is not touched: once the pull request is merged, a
developer bumps it through the normal process. Until then `update` keeps the
submodule on its hotfix branch, and afterwards moves it to where the checkout
points, as it does for every other submodule.

A fine-grained token covers one GitHub owner, so a submodule needs a token for
its own owner in `/etc/<name>/github-token-<owner>`, e.g.
`github-token-COO-Utilities`, scoped and protected as above. `hotfix` refuses
an edit in a submodule with no token for its owner before committing anything;
put such an edit back with `--undo`.

### Local sources

A clone in `/opt/<name>/extra/` is for changing a package an extra installs,
on the host that runs it. The instrument's installer decides what to build from
it; `install` lets operators run git in each clone, and `doctor` warns while
any is present, with its branch and anything uncommitted or not on GitHub.
Keeping a change is a normal push and pull request from the clone; removing it
and rerunning the installer returns the host to the GitHub build.

## Dashboard

`<name> dashboard` serves a page showing every daemon deployed on the host:
state, restarts, PID, memory, whether the config was edited there, and whether
the checkout is on a hotfix. It refreshes every two seconds, and has start,
stop and restart for each instance and each subsystem, which act exactly as
the CLI's do (a subsystem stops in reverse order).

The **Tiles** button in the header swaps the table for one box per daemon,
tinted by its state, which is easier to keep an eye on through a long night.
Click a box, or a subsystem's name, for its details and start, stop and
restart. The page remembers the choice, and `http://<host>:<port>/#tiles`
always opens in tiles. If the page stops getting updates, the tiles turn grey
so nobody trusts a frozen picture.

It needs Flask and waitress, the `dashboard` extra: have the instrument depend
on `instrumentctl[dashboard]`. `install` renders `<name>-dashboard.service`,
which runs it as the daemon account; polkit lets that account, as a member of
the ops group, start and stop the instrument's units and nothing else.
Whether a host serves it is left to an admin:

```bash
sudo systemctl enable --now <name>-dashboard
```

There is no login. Anyone who can reach the page can stop the daemons, so it
listens on loopback unless `[dashboard] bind` says otherwise, and that should
only be on a private network. Each action is logged with the address it came
from: `journalctl -u <name>-dashboard`.

## Telemetry

Daemons built on libby export OpenTelemetry traces and request metrics when
`/etc/<name>/otel.env` names the telemetry backend:

```bash
OTEL_EXPORTER_OTLP_ENDPOINT=http://<backend>:4318
```

Every instance reads the file, so a restart turns export on. The instrument
must depend on `libby[otel]`. Without the file nothing is exported.

The backend is libby's (`libby.telemetry_backend`): an OpenTelemetry Collector
fanning out to Prometheus, Tempo and Loki, as plain systemd services. Name the
host role that runs it, and optionally where it listens and what it keeps:

```toml
[telemetry]
backend_host = "<role>"         # the role in /etc/<name>/host
# otlp_bind = "0.0.0.0"         # where the Collector takes OTLP, from every daemon host
# query_bind = "127.0.0.1"      # where Prometheus, Tempo and Loki answer Grafana
# metrics_retention = "5y"
# trace_retention = "336h"
```

On that host `install` downloads libby's pinned releases, checks each against
its SHA-256, and unpacks them into `/opt/<name>/telemetry/bin`. It renders
their configs into `/etc/<name>/telemetry/` and the units `<name>-otelcol`,
`<name>-prometheus`, `<name>-tempo` and `<name>-loki`, with data under
`/var/lib/<name>/telemetry`. No package repositories or containers are
involved.

On every host with an `otel.env`, `install` fetches the same pinned Collector
and renders `<name>-otel-agent.service`, which ships the instrument's journal,
the log files in `paths.logs` and this host's metrics to the backend.

Whether these run is an operator's call; `install` prints the command:

```bash
sudo systemctl enable --now <name>-otelcol <name>-prometheus <name>-tempo <name>-loki
sudo systemctl enable --now <name>-otel-agent
```

`<name> doctor` checks the file, the backend's reachability, the SDK in the
venv, the agent, and on the backend host its binaries and services.

## Tests

```bash
uv run --extra test pytest
```

They build a throwaway host tree and exercise real directory reads, stubbing
only systemd. The rendering tests assert that no `@placeholder@` survives,
which is what catches a template gaining a variable nobody wired up.

To see the dashboard without systemd, run it against a pretend host whose
daemons start, stop, crash and restart in memory:

```bash
uv run --extra test python scripts/dashboard_demo.py    # then open http://127.0.0.1:8750/
```

`--hotfix` puts the pretend checkout on a hotfix branch, to see those warnings.

## Host setup

Every instrument installs the same way. The instrument's own docs add only its
apt packages and host roles.

```bash
sudo apt install acl git curl
sudo git clone --recurse-submodules <repo-url> /opt/<name>/app
sudo /opt/<name>/app/systemd/install.sh <dev-user> <operator>... --host-role <role> [--extra <name>]
# log out and back in, for the new groups and PATH
$EDITOR /etc/<name>/secrets.env    # the credentials doctor asks for
<name> doctor
```

Each instrument keeps a short `install.sh`, since building the virtualenv has
to happen before this code exists on the host. It bootstraps a pinned uv,
refreshes the lock, syncs, and hands over:

```bash
"$UV_BIN" lock --upgrade
"$UV_BIN" sync --all-packages "${EXTRA_FLAGS[@]}"
exec "$VENV_DIR/bin/<name>" install "${INSTALL_ARGS[@]}"
```

A host that needs an optional dependency, such as a camera module only one
host can build, passes `--extra <name>`. `install.sh` records it in
`/etc/<name>/extras` once the sync succeeds, and every later run syncs with the
recorded extras, so a plain rerun keeps them. `doctor` reports a recorded extra
whose packages are gone from the venv, which is what a plain `uv sync` by hand
leaves behind.

`<name> install` then converges the host, reporting only what it changes:

- creates the ops group and the daemon account, and enrols each user named
  (the dev user included) into the ops group and `systemd-journal`;
- makes `/etc/<name>`, `/etc/<name>/instances` and `/var/log/<name>`, seeds
  `secrets.env`, and records `--host-role` in `/etc/<name>/host`. The role is
  never guessed: with neither, `install` stops. Once recorded it is kept; edit
  the file to change it;
- renders the template unit, the polkit rule, the sudoers drop-in, the two
  helper scripts and `/etc/profile.d/<name>.sh`, which puts the venv's `bin`
  on every login shell's `PATH`, so `python` and the venv's tools need no
  `activate`;
- gives `/opt/<name>` and `/etc/<name>` to the daemon account and the ops
  group: group-writable, setgid, with a default ACL so files anyone adds later
  stay group-writable whatever their umask. git is told to trust the checkout
  and to keep what it writes group-writable.

Operators can therefore pull, hotfix, sync the venv and edit configs without
sudo. That grants nothing new: they already decide what the daemons run,
through the configs they edit and the restarts they trigger. The exceptions:

- `secrets.env` stays `root:<ops> 660`, editable without sudo but kept out of
  the recursive hand-over;
- the GitHub token is root-owned and only readable by the ops group;
- `/etc/<name>/deploy-key` is `root:root 600`: the SSH key `install.sh` fetches
  a private dependency with, registered as a read-only deploy key on that repo
  and copied to every host, since `uv lock` resolves every extra everywhere;
- `/var/log/<name>` is written only by the daemons.

Re-run `install.sh` to enrol another operator, after a dependency change, or
to repair a host. Adding a daemon needs none of this: `<name> deploy <instance>`.
`doctor` compares every rendered file against what `install` would write now,
and checks that both trees are still shared with the ops group and that the
recorded extras are installed.

## Releasing

A release is an annotated tag `instrumentctl-X.Y.Z`; the package version comes
from it, and pushing it posts the tag message to Slack. See
[RELEASING.md](RELEASING.md).
