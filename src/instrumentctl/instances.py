"""
An instance is a name, e.g. ``hsfei_adc``, with three files behind it:

- ``<repo>/systemd/instances/<name>.env``, which says which daemon script to
  run and where its config is deployed;
- ``<repo>/config/<subsystem>/<name>.yaml``, the config as committed;
- their deployed copies, ``<etc>/instances/<name>.env`` and whatever path the
  ``.env`` gives as the config.

Deployed means the ``.env`` is in ``<etc>/instances/``, since that is what the
template unit reads.
"""
from __future__ import annotations

import importlib
import os
import re
import socket
from dataclasses import dataclass
from importlib import metadata
from pathlib import Path
from typing import Any, Dict, Iterable, Iterator, List, Mapping, Optional, Tuple

import yaml

from .product import Product

NAME_RE = re.compile(r"^[a-z][a-z0-9_]*$")
REQUIREMENT_NAME_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")


def _default_repo_dir(product: Product, repo_hint: Optional[Path]) -> Path:
    # The instrument passes where it was imported from. Under an editable
    # install that is inside the checkout the daemons run from; from a wheel it
    # is site-packages, which has no instance files, so the standard path wins.
    if repo_hint and (repo_hint / "systemd" / "instances").is_dir():
        return repo_hint
    return Path(f"/opt/{product.name}/app")


@dataclass(frozen=True)
class Paths:
    """The filesystem layout, overridable for testing and odd hosts.

    Carries the product so every command reaches it through the one argument
    they all already take.
    """

    product: Product
    repo: Path
    venv: Path
    etc: Path
    logs: Path
    # Host-local clones a host installs an extra from instead of GitHub
    extra: Path

    @classmethod
    def from_env(cls, product: Product, repo_hint: Optional[Path] = None,
                 environ: Optional[Mapping[str, str]] = None) -> "Paths":
        """Resolve each path: <PREFIX>_*_DIR, then instrument.toml, then default."""
        environ = os.environ if environ is None else environ

        def resolve_dir(key: str, configured: Optional[str], default: str) -> Path:
            return Path(environ.get(product.env_key(key)) or configured or default)

        return cls(
            product=product,
            repo=resolve_dir("REPO_DIR", product.repo_dir,
                             str(_default_repo_dir(product, repo_hint))),
            venv=resolve_dir("VENV_DIR", product.venv_dir, f"/opt/{product.name}/venv"),
            etc=resolve_dir("ETC_DIR", product.etc_dir, f"/etc/{product.name}"),
            logs=resolve_dir("LOGS_DIR", product.logs_dir, f"/var/log/{product.name}"),
            extra=resolve_dir("EXTRA_DIR", product.extra_dir, f"/opt/{product.name}/extra"),
        )

    @property
    def opt(self) -> Path:
        """The instrument's tree under /opt, holding the venv and checkout by default."""
        return Path("/opt") / self.product.name

    @property
    def instances(self) -> Path:
        """Deployed instance files, read by the template unit."""
        return self.etc / "instances"

    @property
    def repo_instances(self) -> Path:
        """Instance files as committed."""
        return self.repo / "systemd" / "instances"

    @property
    def secrets(self) -> Path:
        """Shared secrets, read by every unit."""
        return self.etc / "secrets.env"

    @property
    def otel_env(self) -> Path:
        """Names the telemetry backend; its absence means telemetry is off."""
        return self.etc / "otel.env"

    @property
    def telemetry_bin(self) -> Path:
        """The pinned telemetry binaries: the agent's Collector, and the backend's."""
        return self.opt / "telemetry" / "bin"

    @property
    def telemetry_etc(self) -> Path:
        """The telemetry backend's rendered configs."""
        return self.etc / "telemetry"

    @property
    def telemetry_data(self) -> Path:
        """Where Prometheus, Tempo and Loki keep their data."""
        return Path("/var/lib") / self.product.name / "telemetry"

    @property
    def otel_agent_config(self) -> Path:
        """The telemetry agent's Collector config."""
        return self.etc / "otel-agent.yaml"

    @property
    def deploy_key(self) -> Path:
        """The SSH key install.sh fetches private dependencies with."""
        return self.etc / "deploy-key"

    @property
    def extras(self) -> Path:
        """The optional dependencies install.sh syncs on this host."""
        return self.etc / "extras"

    @property
    def host_file(self) -> Path:
        """This host's role, written once by install."""
        return self.etc / "host"

    @property
    def github_token(self) -> Path:
        """The token hotfix pushes and opens pull requests with."""
        return self.etc / "github-token"

    def owner_token(self, owner: str) -> Path:
        """The token hotfix uses for a submodule whose repository ``owner`` holds."""
        return self.etc / f"github-token-{owner}"

    @property
    def owner_tokens(self) -> List[Path]:
        """Every per-owner token present on this host."""
        return sorted(self.etc.glob("github-token-*"))

    def config(self, instance: str) -> Path:
        """An instance's deployed config, which the unit passes to the daemon."""
        return self.etc / f"{instance}.yaml"


def host_role(paths: Paths) -> str:
    """Return this host's role, from <etc>/host or its short hostname."""
    path = paths.etc / "host"
    if path.is_file():
        role = path.read_text(encoding="utf-8").strip()
        if role:
            return role
    return socket.gethostname().split(".")[0]


def assigned_host(product: Product, env_file: Path) -> Optional[str]:
    """Return the host an instance file claims, or None when it claims none."""
    if not env_file.is_file():
        return None
    return read_env(env_file).get(product.env_key("HOST")) or None


class TargetError(Exception):
    """A name on the command line matched nothing."""


def _names_in(directory: Path) -> List[str]:
    if not directory.is_dir():
        return []
    return sorted(p.stem for p in directory.glob("*.env") if p.is_file())


def extra_checkouts(paths: Paths) -> List[Path]:
    """Git clones in the extra directory, sorted."""
    if not paths.extra.is_dir():
        return []
    return sorted(p for p in paths.extra.iterdir() if (p / ".git").exists())


def deployed(paths: Paths) -> List[str]:
    """Instances deployed on this host, sorted."""
    return _names_in(paths.instances)


def in_repo(paths: Paths) -> List[str]:
    """Instances defined in the repo, sorted."""
    return _names_in(paths.repo_instances)


def repo_configs(paths: Paths, name: str) -> List[Path]:
    """Committed configs for an instance. Exactly one is the healthy case."""
    return sorted((paths.repo / "config").glob(f"*/{name}.yaml"))


def read_env(path: Path) -> Dict[str, str]:
    """Parse a systemd EnvironmentFile: KEY=VALUE lines, # comments."""
    values = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
            value = value[1:-1]
        values[key.strip()] = value
    return values


def _secret_keys(node: Any, suffix: str,
                 prefix: str = "") -> Iterator[Tuple[str, str]]:
    """Yield (config key, variable name) for every credential key in a config."""
    if not isinstance(node, Mapping):
        return
    for key, value in node.items():
        path = f"{prefix}.{key}" if prefix else str(key)
        if str(key).endswith(suffix) and isinstance(value, str) and value:
            yield path, value
        else:
            yield from _secret_keys(value, suffix, path)


BROKER_SECRET_ATTRIBUTES = ("BROKER_USER_ENV", "BROKER_PASSWORD_ENV")


def _broker_secrets(product: Product) -> List[str]:
    """Return the broker credential variables every daemon needs.

    They are named in the instrument's own ``<name>.daemon`` module, the base
    its daemons share (e.g. ``hispec.daemon``), as ``BROKER_USER_ENV`` and
    ``BROKER_PASSWORD_ENV``. An instrument without that module, or without
    those names, has no broker login to report.
    """
    # Imported here, not at the top: it pulls in libby, and the CLI has to keep
    # working on a host whose venv is broken, which is when doctor is run.
    # Anything failing in that import means the same as no module at all.
    try:
        daemon = importlib.import_module(f"{product.name}.daemon")
    except Exception:  # pylint: disable=broad-exception-caught
        return []
    names = (getattr(daemon, attribute, None) for attribute in BROKER_SECRET_ATTRIBUTES)
    return [name for name in names if isinstance(name, str) and name]


def required_secrets(paths: Paths) -> Dict[str, List[str]]:
    """Map each variable this host needs to the reasons it is needed.

    Derived from the deployed configs rather than a list someone maintains,
    which is how the installer's own list went stale.
    """
    needed: Dict[str, List[str]] = {
        name: ["every daemon (broker login)"] for name in _broker_secrets(paths.product)
    }
    for instance in deployed(paths):
        config = paths.config(instance)
        if not config.is_file():
            continue
        parsed = yaml.safe_load(config.read_text(encoding="utf-8")) or {}
        for key, variable in _secret_keys(parsed, paths.product.secret_key_suffix):
            needed.setdefault(variable, []).append(f"{instance} ({key})")
    return needed


def secrets_set(paths: Paths) -> Optional[Dict[str, str]]:
    """Return the variables secrets.env defines, or None if it cannot be read."""
    try:
        return read_env(paths.secrets)
    except OSError:
        return None


def recorded_extras(paths: Paths) -> List[str]:
    """Return the extras install.sh recorded for this host, if any."""
    if not paths.extras.is_file():
        return []
    return paths.extras.read_text(encoding="utf-8").split()


def extra_requirements(requirements: Iterable[str], extra: str) -> List[str]:
    """Return the distribution names an extra adds, from ``Requires-Dist`` lines."""
    marker = re.compile(rf"""\bextra\s*==\s*["']{re.escape(extra)}["']""")
    names = []
    for line in requirements:
        _, _, markers = line.partition(";")
        name = REQUIREMENT_NAME_RE.match(line)
        if name and marker.search(markers):
            names.append(name.group(0))
    return names


def missing_from_venv(names: Iterable[str]) -> List[str]:
    """Return the distributions not installed in the running interpreter."""
    missing = []
    for name in names:
        try:
            metadata.distribution(name)
        except metadata.PackageNotFoundError:
            missing.append(name)
    return missing


def resolve(targets: Iterable[str], names: List[str]) -> List[str]:
    """Expand command-line targets against the instances in ``names``.

    A target is an instance name (``hsfei_adc``), the prefix every instance in
    a subsystem shares (``hsfei``), or ``all``. Targets keep their command-line
    order, so ``start hspower hsfei`` powers up before it starts the
    mechanisms. Duplicates are dropped, and a target matching nothing is an
    error.
    """
    selected: List[str] = []
    for target in targets:
        if target == "all":
            hits = list(names)
        elif target in names:
            hits = [target]
        else:
            prefix = target.rstrip("_") + "_"
            hits = [n for n in names if n.startswith(prefix)]
        if not hits:
            raise TargetError(target)
        selected.extend(n for n in hits if n not in selected)
    return selected
