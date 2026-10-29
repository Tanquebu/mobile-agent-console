#!/usr/bin/env python3
import ipaddress
import json
import os
import re
import selectors
import stat
import subprocess
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from itertools import islice
from pathlib import Path

SUPPORTED_CONFIG_SCHEMA_VERSIONS = {1, 2, 3}
MAX_CONFIG_BYTES = 64 * 1024
MAX_RESPONSE_BYTES = 128 * 1024
MAX_FILESYSTEMS = 16
MAX_EXPECTED_LISTENERS = 128
MAX_PROCESS_LABELS = 128
MAX_CONTAINER_LABELS = 50
MAX_SERVICE_POLICIES = 50
MAX_PROCESSES_SCANNED = 4096
MAX_FDS_PER_PROCESS = 1024
MAX_TOP_PROCESSES = 10
MAX_PROCESS_GROUPS = 20
MAX_LISTENERS = 50
MAX_LISTENERS_SCANNED = 1000
MAX_DOCKER_OUTPUT_BYTES = 64 * 1024
MAX_SERVICE_STATE_BYTES = 256 * 1024
MAX_TMUX_ORPHAN_STATE_BYTES = 256 * 1024
MAX_TMUX_ORPHANS = 50
DOCKER_TIMEOUT_SECONDS = 2
DOCKER_BINARY = "/usr/bin/docker"
SAFE_LABEL = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 _.+-]{0,63}$")
SAFE_NAME_CHAR = re.compile(r"[^A-Za-z0-9_.+-]")
SAFE_PROCESS_KEY = re.compile(r"^[A-Za-z0-9_.+?\-]{1,64}$")
SAFE_CONTAINER_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$")
# `supervisore:nome`: un identificatore stabile scelto da chi ha creato il
# servizio, non un `comm` dedotto dal processo (ADR 012).
SAFE_SERVICE_KEY = re.compile(r"^[a-z0-9_]{1,16}:[A-Za-z0-9][A-Za-z0-9_.@\\-]{0,127}$")
SUPERVISORS = {"systemd_system", "systemd_user", "pm2"}
STATUSES = {"ok", "warning", "critical", "unknown"}
SCOPES = {"loopback", "tailscale", "wildcard", "other"}
TAILSCALE_IPV6 = ipaddress.ip_network("fd7a:115c:a1e0::/48")


class CollectorConfigError(ValueError):
    pass


@dataclass(frozen=True)
class Thresholds:
    memory_available_warning_percent: float = 20
    memory_available_critical_percent: float = 10
    swap_used_warning_percent: float = 50
    swap_used_critical_percent: float = 80
    load_per_cpu_warning: float = 1
    load_per_cpu_critical: float = 2
    process_group_warning_count: int = 5
    process_group_critical_count: int = 10


@dataclass(frozen=True)
class FilesystemConfig:
    label: str
    path: Path
    warning_percent: float = 80
    critical_percent: float = 90


@dataclass(frozen=True)
class ListenerExpectation:
    port: int
    scopes: frozenset[str]


@dataclass(frozen=True)
class SwapIoSampleConfig:
    duration_ms: int = 100
    warning_pages_delta: int = 1
    critical_pages_delta: int = 128


@dataclass(frozen=True)
class ProcessPolicy:
    label: str | None = None
    warning_count: int | None = None
    critical_count: int | None = None
    warning_rss_bytes: int | None = None
    critical_rss_bytes: int | None = None


@dataclass(frozen=True)
class ContainerPolicy:
    label: str
    # `essential`: se non e' in esecuzione l'host e' critico. `optional`: resta
    # visibile con il suo stato, ma non concorre alla severita' — e' un
    # servizio che si puo' decidere di riavviare con calma.
    priority: str = "optional"


@dataclass(frozen=True)
class DockerConfig:
    enabled: bool = False
    container_policies: dict[str, ContainerPolicy] = field(default_factory=dict)
    # Con `state_file` la raccolta arriva dal file scritto da
    # docker-state-collector.py invece che da un subprocess: il collector gira
    # in un mount namespace e AppArmor gli nega la connect() al socket Docker
    # rootless (ADR 011). Senza, resta il comportamento storico a subprocess.
    state_file: str | None = None
    max_age_seconds: int = 120


@dataclass(frozen=True)
class ServicePolicy:
    label: str
    # Stessa semantica delle policy sui container: `essential` fermo rende
    # l'host critico, `optional` resta visibile senza concorrere alla severita'.
    priority: str = "optional"


@dataclass(frozen=True)
class ServicesConfig:
    """Servizi supervisionati fuori da Docker: systemd e pm2 (ADR 012).

    Senza `state_file` il componente non viene emesso affatto: un host che non
    lo configura non deve vedere una scheda vuota.
    """

    state_file: str | None = None
    max_age_seconds: int = 120
    policies: dict[str, ServicePolicy] = field(default_factory=dict)


@dataclass(frozen=True)
class TmuxOrphansConfig:
    state_file: str | None = None
    max_age_seconds: int = 120
    grace_seconds: int = 300
    critical_memory_bytes: int = 1_073_741_824
    critical_swap_bytes: int = 536_870_912


@dataclass(frozen=True)
class CollectorConfig:
    schema_version: int = 1
    thresholds: Thresholds = Thresholds()
    swap_io_sample: SwapIoSampleConfig = SwapIoSampleConfig()
    filesystems: tuple[FilesystemConfig, ...] = ()
    expected_listeners: tuple[ListenerExpectation, ...] = ()
    process_labels: dict[str, str] = field(default_factory=dict)
    process_policies: dict[str, ProcessPolicy] = field(default_factory=dict)
    docker: DockerConfig = DockerConfig()
    services: ServicesConfig = ServicesConfig()
    tmux_orphans: TmuxOrphansConfig = TmuxOrphansConfig()


@dataclass(frozen=True)
class ProcessSample:
    pid: int
    name: str
    rss_bytes: int
    age_seconds: int
    # `None` = swap non accertata per questo processo (file non leggibile),
    # distinta da 0 = processo senza pagine in swap.
    swap_bytes: int | None = None


@dataclass(frozen=True)
class DockerCommandResult:
    returncode: int
    stdout: bytes
    excessive: bool = False


@dataclass(frozen=True)
class DockerContainerRow:
    name: str
    status: str
    memory_bytes: int | None = None


@dataclass(frozen=True)
class ServiceRow:
    supervisor: str
    name: str
    # Stringa grezza del supervisore (`active:running`, `online`, ...): la
    # classificazione avviene qui, non nell'helper che l'ha raccolta.
    status: str
    restarts: int | None = None
    memory_bytes: int | None = None


@dataclass(frozen=True)
class ServiceState:
    available: bool
    rows: list[ServiceRow] = field(default_factory=list)
    # Quali supervisori hanno risposto: da questo dipende se una policy assente
    # dall'elenco significa "servizio sparito" o "non accertato".
    supervisors: dict[str, bool] = field(default_factory=dict)
    reason: str | None = None
    age_seconds: int | None = None
    truncated: bool = False


@dataclass(frozen=True)
class TmuxOrphanRow:
    pane_pid: int
    age_seconds: int
    tasks: int | None
    memory_bytes: int | None
    memory_peak_bytes: int | None
    swap_bytes: int | None
    control_id: str | None = None


@dataclass(frozen=True)
class TmuxOrphanState:
    available: bool
    rows: list[TmuxOrphanRow] = field(default_factory=list)
    scanned_scopes: int = 0
    reason: str | None = None
    age_seconds: int | None = None
    truncated: bool = False


@dataclass(frozen=True)
class DockerState:
    """Evidenza Docker gia' estratta, qualunque sia la fonte.

    `available=False` non e' mai "nessun container": e' assenza di evidenza, e
    porta sempre un reason esplicito.
    """

    available: bool
    rows: list[DockerContainerRow] = field(default_factory=list)
    reason: str | None = None
    age_seconds: int | None = None
    truncated: bool = False


DockerRunner = Callable[[], DockerCommandResult]
DockerStateProvider = Callable[[], DockerState]
ServiceStateProvider = Callable[[], ServiceState]
Statvfs = Callable[[str], os.statvfs_result]
Clock = Callable[[], float]
Sleeper = Callable[[float], None]


def require_mapping(value: object, label: str) -> dict[str, object]:
    if not isinstance(value, dict):
        raise CollectorConfigError(f"{label} must be an object")
    return value


def require_keys(value: dict[str, object], allowed: set[str], label: str) -> None:
    unknown = set(value) - allowed
    if unknown:
        raise CollectorConfigError(f"{label} contains unsupported fields")


def number(value: object, label: str, minimum: float, maximum: float) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise CollectorConfigError(f"{label} must be numeric")
    result = float(value)
    if not minimum <= result <= maximum:
        raise CollectorConfigError(f"{label} is outside the supported range")
    return result


def integer(value: object, label: str, minimum: int, maximum: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise CollectorConfigError(f"{label} must be an integer")
    if not minimum <= value <= maximum:
        raise CollectorConfigError(f"{label} is outside the supported range")
    return value


def safe_label(value: object, label: str) -> str:
    if not isinstance(value, str) or not SAFE_LABEL.fullmatch(value):
        raise CollectorConfigError(f"{label} is invalid")
    return value


def parse_thresholds(value: object, schema_version: int) -> Thresholds:
    if value is None:
        return Thresholds()
    raw = require_mapping(value, "thresholds")
    fields = set(Thresholds.__dataclass_fields__)
    if schema_version >= 2:
        fields -= {
            "swap_used_critical_percent",
            "process_group_warning_count",
            "process_group_critical_count",
        }
    require_keys(raw, fields, "thresholds")
    defaults = Thresholds()
    percentages = {
        name: number(raw.get(name, getattr(defaults, name)), name, 0, 100)
        for name in (
            "memory_available_warning_percent",
            "memory_available_critical_percent",
            "swap_used_warning_percent",
            "swap_used_critical_percent",
        )
    }
    load_warning = number(
        raw.get("load_per_cpu_warning", defaults.load_per_cpu_warning),
        "load_per_cpu_warning",
        0,
        100,
    )
    load_critical = number(
        raw.get("load_per_cpu_critical", defaults.load_per_cpu_critical),
        "load_per_cpu_critical",
        0,
        100,
    )
    group_warning = integer(
        raw.get("process_group_warning_count", defaults.process_group_warning_count),
        "process_group_warning_count",
        2,
        1000,
    )
    group_critical = integer(
        raw.get("process_group_critical_count", defaults.process_group_critical_count),
        "process_group_critical_count",
        2,
        1000,
    )
    if percentages["memory_available_critical_percent"] > percentages[
        "memory_available_warning_percent"
    ]:
        raise CollectorConfigError("memory critical threshold must not exceed warning")
    if schema_version == 1 and percentages["swap_used_warning_percent"] > percentages[
        "swap_used_critical_percent"
    ]:
        raise CollectorConfigError("swap warning threshold must not exceed critical")
    if load_warning > load_critical or (
        schema_version == 1 and group_warning > group_critical
    ):
        raise CollectorConfigError("warning thresholds must not exceed critical thresholds")
    return Thresholds(
        **percentages,
        load_per_cpu_warning=load_warning,
        load_per_cpu_critical=load_critical,
        process_group_warning_count=group_warning,
        process_group_critical_count=group_critical,
    )


def parse_swap_io_sample(value: object) -> SwapIoSampleConfig:
    raw = require_mapping({} if value is None else value, "swap_io_sample")
    require_keys(
        raw,
        {"duration_ms", "warning_pages_delta", "critical_pages_delta"},
        "swap_io_sample",
    )
    defaults = SwapIoSampleConfig()
    duration = integer(raw.get("duration_ms", defaults.duration_ms), "swap sample duration", 10, 500)
    warning = integer(
        raw.get("warning_pages_delta", defaults.warning_pages_delta),
        "swap sample warning delta",
        1,
        1_000_000_000,
    )
    critical = integer(
        raw.get("critical_pages_delta", defaults.critical_pages_delta),
        "swap sample critical delta",
        1,
        1_000_000_000,
    )
    if warning > critical:
        raise CollectorConfigError("swap sample warning threshold must not exceed critical")
    return SwapIoSampleConfig(duration, warning, critical)


def parse_process_policies(value: object) -> dict[str, ProcessPolicy]:
    raw = require_mapping({} if value is None else value, "process_policies")
    if len(raw) > MAX_PROCESS_LABELS:
        raise CollectorConfigError("process policies exceeds limit")
    result: dict[str, ProcessPolicy] = {}
    for name, policy_value in raw.items():
        if not isinstance(name, str) or not SAFE_PROCESS_KEY.fullmatch(name):
            raise CollectorConfigError("process policy key is invalid")
        policy = require_mapping(policy_value, f"process_policies[{name}]")
        fields = {
            "label",
            "warning_count",
            "critical_count",
            "warning_rss_bytes",
            "critical_rss_bytes",
        }
        require_keys(policy, fields, "process policy")
        limits: dict[str, int | None] = {}
        for key in fields - {"label"}:
            maximum = 4096 if key.endswith("count") else 2**63 - 1
            raw_limit = policy.get(key)
            limits[key] = (
                None
                if raw_limit is None
                else integer(raw_limit, f"process policy {key}", 1, maximum)
            )
        if all(value is None for value in limits.values()):
            raise CollectorConfigError("process policy must define a count or RSS limit")
        if (
            limits["warning_count"] is not None
            and limits["critical_count"] is not None
            and limits["warning_count"] > limits["critical_count"]
        ) or (
            limits["warning_rss_bytes"] is not None
            and limits["critical_rss_bytes"] is not None
            and limits["warning_rss_bytes"] > limits["critical_rss_bytes"]
        ):
            raise CollectorConfigError("process policy warning limit must not exceed critical")
        label_value = policy.get("label")
        label = None if label_value is None else safe_label(label_value, "process policy label")
        result[name] = ProcessPolicy(label=label, **limits)
    return result


def parse_services(value: object) -> ServicesConfig:
    raw = require_mapping({} if value is None else value, "services")
    require_keys(raw, {"state_file", "max_age_seconds", "policies"}, "services")
    state_file = raw.get("state_file")
    if state_file is not None and (
        not isinstance(state_file, str)
        or len(state_file) > 4096
        or not Path(state_file).is_absolute()
        or "\x00" in state_file
    ):
        raise CollectorConfigError("services state file is invalid")
    max_age_seconds = raw.get("max_age_seconds", 120)
    if (
        isinstance(max_age_seconds, bool)
        or not isinstance(max_age_seconds, int)
        or not 1 <= max_age_seconds <= 3600
    ):
        raise CollectorConfigError("services max age is invalid")
    raw_policies = require_mapping(raw.get("policies", {}), "services policies")
    if len(raw_policies) > MAX_SERVICE_POLICIES:
        raise CollectorConfigError("service policies exceeds limit")
    policies: dict[str, ServicePolicy] = {}
    for key, entry in raw_policies.items():
        if not isinstance(key, str) or not SAFE_SERVICE_KEY.fullmatch(key):
            raise CollectorConfigError("service policy key is invalid")
        if key.split(":", 1)[0] not in SUPERVISORS:
            raise CollectorConfigError("service policy supervisor is unsupported")
        policy = require_mapping(entry, f"services.policies[{key}]")
        require_keys(policy, {"label", "priority"}, "service policy")
        priority = policy.get("priority", "optional")
        if priority not in {"essential", "optional"}:
            raise CollectorConfigError("service priority is invalid")
        policies[key] = ServicePolicy(safe_label(policy.get("label"), "service label"), priority)
    if state_file is None and policies:
        # Policy senza fonte non verrebbero mai valutate, e il silenzio
        # somiglierebbe troppo a "tutto a posto".
        raise CollectorConfigError("service policies require a state file")
    return ServicesConfig(state_file, max_age_seconds, policies)


def parse_tmux_orphans(value: object) -> TmuxOrphansConfig:
    raw = require_mapping(value, "tmux_orphans")
    require_keys(
        raw,
        {
            "state_file",
            "max_age_seconds",
            "grace_seconds",
            "critical_memory_bytes",
            "critical_swap_bytes",
        },
        "tmux_orphans",
    )
    state_file = raw.get("state_file")
    if (
        not isinstance(state_file, str)
        or len(state_file) > 4096
        or not Path(state_file).is_absolute()
        or "\x00" in state_file
    ):
        raise CollectorConfigError("tmux orphan state file is invalid")
    return TmuxOrphansConfig(
        state_file=state_file,
        max_age_seconds=integer(raw.get("max_age_seconds", 120), "tmux orphan max age", 1, 3600),
        grace_seconds=integer(raw.get("grace_seconds", 300), "tmux orphan grace", 0, 86400),
        critical_memory_bytes=integer(
            raw.get("critical_memory_bytes", 1_073_741_824),
            "tmux orphan critical memory",
            1,
            2**63 - 1,
        ),
        critical_swap_bytes=integer(
            raw.get("critical_swap_bytes", 536_870_912),
            "tmux orphan critical swap",
            1,
            2**63 - 1,
        ),
    )


def parse_config(payload: object) -> CollectorConfig:
    raw = require_mapping(payload, "config")
    schema_version = raw.get("schema_version")
    if (
        isinstance(schema_version, bool)
        or not isinstance(schema_version, int)
        or schema_version not in SUPPORTED_CONFIG_SCHEMA_VERSIONS
    ):
        raise CollectorConfigError("unsupported config schema version")
    version_fields = (
        {"expected_tcp_listeners", "process_labels"}
        if schema_version == 1
        else {"tcp_listener_policies", "process_policies", "swap_io_sample", "services"}
    )
    if schema_version == 3:
        version_fields.add("tmux_orphans")
    require_keys(
        raw,
        {
            "schema_version",
            "thresholds",
            "filesystems",
            "docker",
        }
        | version_fields,
        "config",
    )

    raw_filesystems = raw.get("filesystems", [])
    if not isinstance(raw_filesystems, list) or len(raw_filesystems) > MAX_FILESYSTEMS:
        raise CollectorConfigError("filesystems exceeds limit")
    filesystems: list[FilesystemConfig] = []
    seen_labels: set[str] = set()
    for index, item in enumerate(raw_filesystems):
        entry = require_mapping(item, f"filesystems[{index}]")
        require_keys(entry, {"label", "path", "warning_percent", "critical_percent"}, "filesystem")
        label = safe_label(entry.get("label"), "filesystem label")
        path_value = entry.get("path")
        if (
            not isinstance(path_value, str)
            or len(path_value) > 4096
            or not Path(path_value).is_absolute()
            or "\x00" in path_value
        ):
            raise CollectorConfigError("filesystem path must be absolute")
        warning = number(entry.get("warning_percent", 80), "filesystem warning", 0, 100)
        critical = number(entry.get("critical_percent", 90), "filesystem critical", 0, 100)
        if warning > critical or label in seen_labels:
            raise CollectorConfigError("filesystem thresholds or label are invalid")
        seen_labels.add(label)
        filesystems.append(FilesystemConfig(label, Path(path_value), warning, critical))

    listener_field = "expected_tcp_listeners" if schema_version == 1 else "tcp_listener_policies"
    raw_listeners = raw.get(listener_field, [])
    if not isinstance(raw_listeners, list) or len(raw_listeners) > MAX_EXPECTED_LISTENERS:
        raise CollectorConfigError("expected listeners exceeds limit")
    expected: list[ListenerExpectation] = []
    seen_ports: set[int] = set()
    for index, item in enumerate(raw_listeners):
        entry = require_mapping(item, f"{listener_field}[{index}]")
        scopes_field = "scopes" if schema_version == 1 else "allowed_scopes"
        require_keys(entry, {"port", scopes_field}, "listener policy")
        port = integer(entry.get("port"), "listener port", 1, 65535)
        scopes = entry.get(scopes_field)
        if (
            not isinstance(scopes, list)
            or not scopes
            or len(scopes) > len(SCOPES)
            or any(scope not in SCOPES for scope in scopes)
            or len(set(scopes)) != len(scopes)
            or port in seen_ports
        ):
            raise CollectorConfigError("listener scopes or port are invalid")
        seen_ports.add(port)
        expected.append(ListenerExpectation(port, frozenset(scopes)))

    process_policies: dict[str, ProcessPolicy] = {}
    process_labels: dict[str, str] = {}
    if schema_version == 1:
        raw_labels = require_mapping(raw.get("process_labels", {}), "process_labels")
        if len(raw_labels) > MAX_PROCESS_LABELS:
            raise CollectorConfigError("process labels exceeds limit")
        for name, label in raw_labels.items():
            if not isinstance(name, str) or not SAFE_PROCESS_KEY.fullmatch(name):
                raise CollectorConfigError("process label key is invalid")
            process_labels[name] = safe_label(label, "process label")
    else:
        process_policies = parse_process_policies(raw.get("process_policies"))
        process_labels = {
            name: policy.label
            for name, policy in process_policies.items()
            if policy.label is not None
        }

    raw_docker = require_mapping(raw.get("docker", {}), "docker")
    docker_fields = {"enabled"}
    if schema_version >= 2:
        docker_fields |= {"container_policies", "state_file", "max_age_seconds"}
    else:
        docker_fields |= {"container_labels"}
    require_keys(raw_docker, docker_fields, "docker")
    enabled = raw_docker.get("enabled", False)
    if not isinstance(enabled, bool):
        raise CollectorConfigError("docker enabled must be boolean")
    state_file = raw_docker.get("state_file")
    if state_file is not None and (
        not isinstance(state_file, str)
        or len(state_file) > 4096
        or not Path(state_file).is_absolute()
        or "\x00" in state_file
    ):
        raise CollectorConfigError("docker state file is invalid")
    max_age_seconds = raw_docker.get("max_age_seconds", 120)
    if (
        isinstance(max_age_seconds, bool)
        or not isinstance(max_age_seconds, int)
        or not 1 <= max_age_seconds <= 3600
    ):
        raise CollectorConfigError("docker max age is invalid")
    # v1 elenca solo le label, come per i processi; la v2 usa policy esplicite
    # che portano label e priorita', nella stessa forma di `process_policies`.
    container_key = "container_policies" if schema_version >= 2 else "container_labels"
    raw_containers = require_mapping(raw_docker.get(container_key, {}), container_key)
    if len(raw_containers) > MAX_CONTAINER_LABELS:
        raise CollectorConfigError("container policies exceeds limit")
    container_policies: dict[str, ContainerPolicy] = {}
    for name, entry in raw_containers.items():
        if not isinstance(name, str) or not SAFE_CONTAINER_NAME.fullmatch(name):
            raise CollectorConfigError("container name is invalid")
        if schema_version == 1:
            container_policies[name] = ContainerPolicy(safe_label(entry, "container label"))
            continue
        policy = require_mapping(entry, f"container_policies[{name}]")
        require_keys(policy, {"label", "priority"}, "container policy")
        priority = policy.get("priority", "optional")
        if priority not in {"essential", "optional"}:
            raise CollectorConfigError("container priority is invalid")
        container_policies[name] = ContainerPolicy(
            safe_label(policy.get("label"), "container label"), priority
        )

    return CollectorConfig(
        schema_version=schema_version,
        thresholds=parse_thresholds(raw.get("thresholds"), schema_version),
        swap_io_sample=(
            parse_swap_io_sample(raw.get("swap_io_sample"))
            if schema_version >= 2
            else SwapIoSampleConfig()
        ),
        filesystems=tuple(filesystems),
        expected_listeners=tuple(expected),
        process_labels=process_labels,
        process_policies=process_policies,
        docker=DockerConfig(enabled, container_policies, state_file, max_age_seconds),
        services=(
            parse_services(raw.get("services")) if schema_version >= 2 else ServicesConfig()
        ),
        tmux_orphans=(
            parse_tmux_orphans(raw.get("tmux_orphans"))
            if schema_version == 3
            else TmuxOrphansConfig()
        ),
    )


def load_config(path: Path) -> CollectorConfig:
    if not path.is_absolute() or any(part in {".", ".."} for part in path.parts):
        raise CollectorConfigError("config path must be absolute and normalized")
    components = path.parts[1:]
    if not components:
        raise CollectorConfigError("config path must identify a file")
    directory_fd: int | None = None
    file_fd: int | None = None
    try:
        directory_fd = os.open(
            "/", os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC
        )
        for component in components[:-1]:
            next_fd = os.open(
                component,
                os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC,
                dir_fd=directory_fd,
            )
            os.close(directory_fd)
            directory_fd = next_fd
        file_fd = os.open(
            components[-1],
            os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW | os.O_CLOEXEC,
            dir_fd=directory_fd,
        )
        before = os.fstat(file_fd)
        if (
            not stat.S_ISREG(before.st_mode)
            or stat.S_IMODE(before.st_mode) != 0o600
            or before.st_uid != os.geteuid()
            or before.st_size > MAX_CONFIG_BYTES
        ):
            raise CollectorConfigError(
                "config must be an owner-only regular file with mode 0600"
            )
        chunks: list[bytes] = []
        remaining = MAX_CONFIG_BYTES + 1
        while remaining:
            chunk = os.read(file_fd, min(64 * 1024, remaining))
            if not chunk:
                break
            chunks.append(chunk)
            remaining -= len(chunk)
        raw = b"".join(chunks)
        after = os.fstat(file_fd)
        if len(raw) > MAX_CONFIG_BYTES:
            raise CollectorConfigError("config exceeds size limit")
        stable_fields = (
            "st_dev",
            "st_ino",
            "st_uid",
            "st_mode",
            "st_size",
            "st_mtime_ns",
            "st_ctime_ns",
        )
        if any(getattr(before, name) != getattr(after, name) for name in stable_fields):
            raise CollectorConfigError("config changed while it was being read")
    except OSError as exc:
        raise CollectorConfigError("config path is unavailable or unsafe") from exc
    finally:
        if file_fd is not None:
            os.close(file_fd)
        if directory_fd is not None:
            os.close(directory_fd)
    try:
        return parse_config(json.loads(raw))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise CollectorConfigError("config is not valid JSON") from exc


def fixed_reason(*reasons: str) -> list[str]:
    return list(dict.fromkeys(reasons))[:8]


def combine_status(statuses: list[str]) -> str:
    if "critical" in statuses:
        return "critical"
    if "warning" in statuses:
        return "warning"
    if "unknown" in statuses:
        return "unknown"
    return "ok"


def percent(part: int, total: int) -> float:
    return round(part * 100 / total, 1) if total > 0 else 0.0


def read_swap_counters(proc_root: Path) -> tuple[int, int]:
    values: dict[str, int] = {}
    for line in (proc_root / "vmstat").read_text(encoding="ascii").splitlines():
        fields = line.split()
        if len(fields) == 2 and fields[0] in {"pswpin", "pswpout"}:
            value = int(fields[1])
            if value < 0:
                raise ValueError
            values[fields[0]] = value
    return values["pswpin"], values["pswpout"]


def sample_swap_io(
    proc_root: Path,
    config: SwapIoSampleConfig,
    *,
    sleep: Sleeper,
    monotonic: Clock,
) -> dict[str, object]:
    unavailable = {
        "available": False,
        "duration_ms": None,
        "pages_in_delta": None,
        "pages_out_delta": None,
    }
    if not 10 <= config.duration_ms <= 500:
        return unavailable
    try:
        first_in, first_out = read_swap_counters(proc_root)
        started = monotonic()
        sleep(config.duration_ms / 1000)
        second_in, second_out = read_swap_counters(proc_root)
        elapsed_ms = round((monotonic() - started) * 1000)
        if (
            second_in < first_in
            or second_out < first_out
            or not 1 <= elapsed_ms <= 1000
        ):
            raise ValueError
    except (OSError, UnicodeError, ValueError, KeyError):
        return unavailable
    return {
        "available": True,
        "duration_ms": elapsed_ms,
        "pages_in_delta": second_in - first_in,
        "pages_out_delta": second_out - first_out,
    }


def read_memory(
    proc_root: Path,
    thresholds: Thresholds,
    *,
    swap_io_config: SwapIoSampleConfig | None = None,
    sleep: Sleeper = time.sleep,
    monotonic: Clock = time.monotonic,
) -> dict[str, object]:
    swap_sample = (
        sample_swap_io(proc_root, swap_io_config, sleep=sleep, monotonic=monotonic)
        if swap_io_config is not None
        else None
    )
    try:
        values: dict[str, int] = {}
        for line in (proc_root / "meminfo").read_text(encoding="ascii").splitlines():
            key, separator, rest = line.partition(":")
            if separator and rest.strip().endswith(" kB"):
                values[key] = int(rest.strip().removesuffix(" kB")) * 1024
        total = values["MemTotal"]
        available = values["MemAvailable"]
        swap_total = values["SwapTotal"]
        swap_used = max(0, swap_total - values["SwapFree"])
        if total <= 0 or not 0 <= available <= total or not 0 <= swap_used <= swap_total:
            raise ValueError
    except (OSError, UnicodeError, ValueError, KeyError):
        unavailable: dict[str, object] = {
            "status": "unknown",
            "reasons": ["memory_unavailable"],
            "total_bytes": None,
            "available_bytes": None,
            "available_percent": None,
            "swap_total_bytes": None,
            "swap_used_bytes": None,
            "swap_used_percent": None,
        }
        if swap_sample is not None:
            unavailable["swap_io_sample"] = swap_sample
            if not swap_sample["available"]:
                unavailable["reasons"] = [
                    "memory_unavailable",
                    "swap_sample_unavailable",
                ]
        return unavailable
    available_percent = percent(available, total)
    swap_percent = percent(swap_used, swap_total)
    status = "ok"
    reasons: list[str] = []
    if swap_sample is None:
        if available_percent <= thresholds.memory_available_critical_percent:
            status, reasons = "critical", ["memory_available_critical"]
        elif available_percent <= thresholds.memory_available_warning_percent:
            status, reasons = "warning", ["memory_available_low"]
        if swap_total and swap_percent >= thresholds.swap_used_critical_percent:
            status, reasons = "critical", [*reasons, "swap_used_critical"]
        elif (
            swap_total
            and swap_percent >= thresholds.swap_used_warning_percent
            and status != "critical"
        ):
            status, reasons = "warning", [*reasons, "swap_used_high"]
    else:
        sample_available = bool(swap_sample["available"])
        activity = (
            int(swap_sample["pages_in_delta"])
            + int(swap_sample["pages_out_delta"])
            if sample_available
            else None
        )
        if (
            available_percent <= thresholds.memory_available_critical_percent
            and activity is not None
            and activity >= swap_io_config.critical_pages_delta
        ):
            status = "critical"
            reasons.extend(["memory_available_critical", "swap_pressure_critical"])
        elif available_percent <= thresholds.memory_available_warning_percent:
            status = "warning"
            reasons.append("memory_available_low")
        if swap_total and swap_percent >= thresholds.swap_used_warning_percent:
            if status == "ok":
                status = "warning"
            reasons.append("swap_used_high")
        if (
            activity is not None
            and activity >= swap_io_config.warning_pages_delta
            and status != "critical"
        ):
            if status == "ok":
                status = "warning"
            reasons.append("swap_activity_high")
        if not sample_available:
            reasons.append("swap_sample_unavailable")
            if status == "ok":
                status = "unknown"
    result: dict[str, object] = {
        "status": status,
        "reasons": fixed_reason(*reasons),
        "total_bytes": total,
        "available_bytes": available,
        "available_percent": available_percent,
        "swap_total_bytes": swap_total,
        "swap_used_bytes": swap_used,
        "swap_used_percent": swap_percent,
    }
    if swap_sample is not None:
        result["swap_io_sample"] = swap_sample
    return result


def read_load(proc_root: Path, thresholds: Thresholds, cpu_count: int | None) -> dict[str, object]:
    try:
        fields = (proc_root / "loadavg").read_text(encoding="ascii").split()
        one, five, fifteen = (float(field) for field in fields[:3])
        cpus = cpu_count or 1
        if min(one, five, fifteen) < 0 or not 1 <= cpus <= 65536:
            raise ValueError
    except (OSError, UnicodeError, ValueError):
        return {
            "status": "unknown",
            "reasons": ["load_unavailable"],
            "one": None,
            "five": None,
            "fifteen": None,
            "cpu_count": None,
            "normalized_one": None,
        }
    normalized = round(one / cpus, 2)
    if normalized >= thresholds.load_per_cpu_critical:
        status, reasons = "critical", ["load_critical"]
    elif normalized >= thresholds.load_per_cpu_warning:
        status, reasons = "warning", ["load_high"]
    else:
        status, reasons = "ok", []
    return {
        "status": status,
        "reasons": reasons,
        "one": round(one, 2),
        "five": round(five, 2),
        "fifteen": round(fifteen, 2),
        "cpu_count": cpus,
        "normalized_one": normalized,
    }


def read_filesystems(config: CollectorConfig, statvfs: Statvfs) -> dict[str, object]:
    items: list[dict[str, object]] = []
    for filesystem in config.filesystems:
        try:
            values = statvfs(str(filesystem.path))
            if (
                values.f_frsize <= 0
                or values.f_blocks <= 0
                or values.f_bavail < 0
                or values.f_bfree < 0
                or values.f_bavail > values.f_bfree
                or values.f_bfree > values.f_blocks
            ):
                raise ValueError
            total = values.f_blocks * values.f_frsize
            available = values.f_bavail * values.f_frsize
            used_percent = percent(total - available, total)
            if used_percent >= filesystem.critical_percent:
                status, reasons = "critical", ["filesystem_used_critical"]
            elif used_percent >= filesystem.warning_percent:
                status, reasons = "warning", ["filesystem_used_high"]
            else:
                status, reasons = "ok", []
            items.append(
                {
                    "label": filesystem.label,
                    "status": status,
                    "reasons": reasons,
                    "total_bytes": total,
                    "available_bytes": available,
                    "used_percent": used_percent,
                }
            )
        except (OSError, ValueError):
            items.append(
                {
                    "label": filesystem.label,
                    "status": "unknown",
                    "reasons": ["filesystem_unavailable"],
                    "total_bytes": None,
                    "available_bytes": None,
                    "used_percent": None,
                }
            )
    statuses = [str(item["status"]) for item in items]
    component_reasons = fixed_reason(
        *(reason for item in items for reason in item["reasons"])
    )
    return {
        "status": combine_status(statuses) if statuses else "unknown",
        "reasons": ["filesystems_not_configured"] if not items else component_reasons,
        "items": items,
    }


def clean_process_name(value: str) -> str:
    return SAFE_NAME_CHAR.sub("?", value.strip())[:64] or "unknown"


def read_process_swap(path: Path) -> int | None:
    """Pagine in swap del processo, da `VmSwap` in /proc/<pid>/status.

    Un thread di kernel non ha `VmSwap` perche' non ha uno spazio di indirizzi:
    e' 0 accertato, non un dato mancante. Un errore di lettura resta `None`.
    """
    try:
        with (path / "status").open("rb") as handle:
            for raw_line in handle:
                if raw_line.startswith(b"VmSwap:"):
                    kilobytes = int(raw_line.split()[1])
                    if kilobytes < 0:
                        return None
                    return kilobytes * 1024
    except (OSError, ValueError, IndexError):
        return None
    return 0


def evaluate_process_policy(
    values: dict[str, int], policy: ProcessPolicy
) -> tuple[str, list[str]]:
    critical_reasons: list[str] = []
    warning_reasons: list[str] = []
    if policy.critical_count is not None and values["count"] >= policy.critical_count:
        critical_reasons.append("process_policy_count_critical")
    elif policy.warning_count is not None and values["count"] >= policy.warning_count:
        warning_reasons.append("process_policy_count_high")
    if (
        policy.critical_rss_bytes is not None
        and values["rss_bytes"] >= policy.critical_rss_bytes
    ):
        critical_reasons.append("process_policy_rss_critical")
    elif (
        policy.warning_rss_bytes is not None
        and values["rss_bytes"] >= policy.warning_rss_bytes
    ):
        warning_reasons.append("process_policy_rss_high")
    if critical_reasons:
        return "critical", critical_reasons
    if warning_reasons:
        return "warning", warning_reasons
    return "ok", []


def read_processes(
    proc_root: Path,
    config: CollectorConfig,
    *,
    page_size: int,
    clock_ticks: int,
) -> tuple[dict[str, object], list[ProcessSample]]:
    try:
        uptime = float((proc_root / "uptime").read_text(encoding="ascii").split()[0])
        pid_paths = sorted(
            (path for path in proc_root.iterdir() if path.name.isdecimal()),
            key=lambda path: int(path.name),
        )
    except (OSError, UnicodeError, ValueError):
        return {
            "status": "unknown",
            "reasons": ["processes_unavailable"],
            "top": [],
            "groups": [],
            "scanned": 0,
            "skipped": 0,
            "inaccessible": 0,
            "truncated": False,
        }, []
    samples: list[ProcessSample] = []
    skipped = 0
    inaccessible = 0
    truncated = len(pid_paths) > MAX_PROCESSES_SCANNED
    # La swap per processo esiste solo nel contratto v2: sotto v1 il file
    # `status` non viene nemmeno aperto, cosi' la raccolta resta invariata.
    collect_swap = config.schema_version >= 2
    for path in pid_paths[:MAX_PROCESSES_SCANNED]:
        try:
            stat_fields = (path / "stat").read_text(encoding="ascii").rstrip()
            closing = stat_fields.rfind(")")
            fields = stat_fields[closing + 2 :].split()
            start_ticks = int(fields[19])
            rss_pages = int(fields[21])
            name = clean_process_name((path / "comm").read_text(encoding="utf-8"))
            pid = int(path.name)
            if closing < 1 or start_ticks < 0 or rss_pages < 0:
                raise ValueError
            age = max(0, int(uptime - start_ticks / clock_ticks))
            swap_bytes = read_process_swap(path) if collect_swap else None
            samples.append(
                ProcessSample(pid, name, rss_pages * page_size, age, swap_bytes)
            )
        except PermissionError:
            inaccessible += 1
        except (OSError, UnicodeError, ValueError, IndexError):
            skipped += 1
    samples.sort(key=lambda item: (-item.rss_bytes, item.pid))
    groups: dict[str, dict[str, int]] = {}
    # Tenuta fuori da `groups` perche' e' l'unica voce che puo' restare `None`:
    # un gruppo con nessun membro leggibile non vale come "zero swap".
    group_swap: dict[str, int | None] = {}
    for sample in samples:
        group = groups.setdefault(sample.name, {"count": 0, "rss_bytes": 0, "oldest_age_seconds": 0})
        group["count"] += 1
        group["rss_bytes"] += sample.rss_bytes
        group["oldest_age_seconds"] = max(group["oldest_age_seconds"], sample.age_seconds)
        if sample.swap_bytes is None:
            group_swap.setdefault(sample.name, None)
        else:
            group_swap[sample.name] = (group_swap.get(sample.name) or 0) + sample.swap_bytes
    ordered_groups = sorted(
        groups.items(), key=lambda item: (-item[1]["rss_bytes"], item[0])
    )
    top_groups: list[dict[str, object]] = []
    status = "ok"
    reasons: list[str] = []
    if config.schema_version == 1:
        for name, values in ordered_groups[:MAX_PROCESS_GROUPS]:
            top_groups.append(
                {
                    "name": name,
                    "label": config.process_labels.get(name),
                    **values,
                }
            )
            if values["count"] >= config.thresholds.process_group_critical_count:
                status, reasons = "critical", ["process_group_count_critical"]
            elif (
                values["count"] >= config.thresholds.process_group_warning_count
                and status != "critical"
            ):
                status, reasons = "warning", ["process_group_count_high"]
    else:
        evaluated: list[tuple[int, str, dict[str, object]]] = []
        severity_rank = {"critical": 0, "warning": 1, "ok": 2}
        for name, values in ordered_groups:
            policy = config.process_policies.get(name)
            group_status, group_reasons = (
                evaluate_process_policy(values, policy) if policy is not None else ("ok", [])
            )
            if group_status == "critical":
                status = "critical"
            elif group_status == "warning" and status != "critical":
                status = "warning"
            reasons.extend(group_reasons)
            policy_status = (
                "not_configured"
                if policy is None
                else "violated"
                if group_status != "ok"
                else "within_limits"
            )
            evaluated.append(
                (
                    severity_rank[group_status],
                    name,
                    {
                        "name": name,
                        "label": config.process_labels.get(name),
                        **values,
                        "swap_bytes": group_swap.get(name),
                        "policy_status": policy_status,
                    },
                )
            )
        evaluated.sort(
            key=lambda item: (item[0], -int(item[2]["rss_bytes"]), item[1])
        )
        top_groups = [item[2] for item in evaluated[:MAX_PROCESS_GROUPS]]
        reasons = fixed_reason(*reasons)
    if inaccessible or (config.schema_version >= 2 and truncated):
        reasons = [*reasons, "processes_partial"]
        if status == "ok":
            status = "unknown"
    def process_item(sample: ProcessSample) -> dict[str, object]:
        item: dict[str, object] = {
            "pid": sample.pid,
            "name": sample.name,
            "label": config.process_labels.get(sample.name),
            "rss_bytes": sample.rss_bytes,
            "age_seconds": sample.age_seconds,
        }
        if collect_swap:
            item["swap_bytes"] = sample.swap_bytes
        return item

    component: dict[str, object] = {
        "status": status if samples else "unknown",
        "reasons": fixed_reason(*reasons) if samples else ["processes_unavailable"],
        "top": [process_item(sample) for sample in samples[:MAX_TOP_PROCESSES]],
        "groups": top_groups,
        "scanned": len(samples),
        "skipped": skipped,
        "inaccessible": inaccessible,
        "truncated": truncated,
    }
    if collect_swap:
        # Ordinamento indipendente da quello per RSS: un processo che ha ceduto
        # quasi tutto alla swap ha per definizione poca memoria residente e non
        # comparirebbe mai nella classifica per RSS.
        swapped = sorted(
            (sample for sample in samples if sample.swap_bytes),
            key=lambda sample: (-(sample.swap_bytes or 0), sample.pid),
        )
        attributed = [sample.swap_bytes for sample in samples if sample.swap_bytes is not None]
        component["top_swap"] = [process_item(sample) for sample in swapped[:MAX_TOP_PROCESSES]]
        component["swap_attributed_bytes"] = sum(attributed) if attributed else None
    return component, samples


def decode_proc_address(encoded: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address:
    if len(encoded) == 8:
        return ipaddress.IPv4Address(bytes.fromhex(encoded)[::-1])
    if len(encoded) == 32:
        chunks = [bytes.fromhex(encoded[index : index + 8])[::-1] for index in range(0, 32, 8)]
        return ipaddress.IPv6Address(b"".join(chunks))
    raise ValueError


def address_scope(encoded: str) -> str:
    address = decode_proc_address(encoded)
    if address.is_unspecified:
        return "wildcard"
    if address.is_loopback:
        return "loopback"
    if isinstance(address, ipaddress.IPv4Address) and address in ipaddress.ip_network("100.64.0.0/10"):
        return "tailscale"
    if isinstance(address, ipaddress.IPv6Address) and address in TAILSCALE_IPV6:
        return "tailscale"
    return "other"


def read_listener_rows(
    proc_root: Path,
) -> tuple[list[tuple[int, str, str]], bool, bool, bool]:
    rows: list[tuple[int, str, str]] = []
    readable = False
    partial = False
    for relative in (Path("net/tcp"), Path("net/tcp6")):
        try:
            all_lines = (proc_root / relative).read_text(encoding="ascii").splitlines()
            readable = True
        except (OSError, UnicodeError):
            partial = True
            continue
        if not all_lines or not {
            "local_address",
            "rem_address",
            "st",
            "inode",
        }.issubset(all_lines[0].split()):
            partial = True
            continue
        lines = all_lines[1:]
        for line in lines:
            if not line.strip():
                continue
            fields = line.split()
            try:
                if fields[3] != "0A":
                    continue
                encoded, port_hex = fields[1].split(":", 1)
                row = (int(port_hex, 16), address_scope(encoded), fields[9])
                if len(rows) < MAX_LISTENERS_SCANNED:
                    rows.append(row)
                else:
                    return rows, True, True, True
            except (IndexError, ValueError):
                partial = True
    return rows, readable, False, partial


def map_socket_processes(
    proc_root: Path, samples: list[ProcessSample], inodes: set[str]
) -> dict[str, str]:
    result: dict[str, str] = {}
    names = {sample.pid: sample.name for sample in samples}
    for pid, name in names.items():
        try:
            descriptors = islice(
                (proc_root / str(pid) / "fd").iterdir(), MAX_FDS_PER_PROCESS
            )
        except OSError:
            continue
        for descriptor in descriptors:
            try:
                target = os.readlink(descriptor)
            except OSError:
                continue
            if target.startswith("socket:[") and target.endswith("]"):
                inode = target[8:-1]
                if inode in inodes:
                    result.setdefault(inode, name)
        if inodes.issubset(result):
            break
    return result


def read_listeners(
    proc_root: Path, config: CollectorConfig, samples: list[ProcessSample]
) -> dict[str, object]:
    rows, readable, scan_truncated, partial = read_listener_rows(proc_root)
    if not readable:
        return {
            "status": "unknown",
            "reasons": ["listeners_unavailable"],
            "items": [],
            "truncated": False,
        }
    inode_names = map_socket_processes(proc_root, samples, {row[2] for row in rows})
    expectations = {item.port: item.scopes for item in config.expected_listeners}
    unique: dict[tuple[int, str, str | None], dict[str, object]] = {}
    status = "ok"
    reasons: list[str] = []
    ownership_partial = False
    for port, scope, inode in rows:
        process_name = inode_names.get(inode)
        ownership_partial = ownership_partial or process_name is None
        configured = port in expectations
        expected = configured and scope in expectations[port]
        if config.schema_version == 1:
            item_status = "ok" if expected else "warning"
            if not expected and scope == "wildcard":
                item_status = "critical"
            item: dict[str, object] = {
                "port": port,
                "address_scope": scope,
                "process_name": process_name,
                "process_label": config.process_labels.get(process_name or ""),
                "expected": expected,
                "status": item_status,
            }
        else:
            policy_status = (
                "allowed" if expected else "violated" if configured else "not_configured"
            )
            item_status = "ok" if expected else "critical" if configured else "warning"
            item = {
                "port": port,
                "bind_scope": scope,
                "external_reachability": "not_assessed",
                "process_name": process_name,
                "process_label": config.process_labels.get(process_name or ""),
                "policy_status": policy_status,
                "status": item_status,
            }
        if item_status == "critical":
            status = "critical"
            reasons.append(
                "wildcard_listener_unexpected"
                if scope == "wildcard"
                else "tcp_listener_unexpected"
            )
        elif item_status == "warning" and status != "critical":
            status = "warning"
            reasons.append(
                "wildcard_listener_unexpected"
                if scope == "wildcard"
                else "tcp_listener_unexpected"
            )
        unique[(port, scope, process_name)] = item
    scope_field = "address_scope" if config.schema_version == 1 else "bind_scope"
    ordered = sorted(
        unique.values(),
        key=lambda item: (int(item["port"]), str(item[scope_field])),
    )
    if partial or (config.schema_version >= 2 and ownership_partial):
        reasons.append("listeners_partial")
        if status == "ok":
            status = "unknown"
    return {
        "status": status,
        "reasons": fixed_reason(*reasons),
        "items": ordered[:MAX_LISTENERS],
        "truncated": scan_truncated or len(ordered) > MAX_LISTENERS,
    }


def run_bounded_process(
    argv: list[str], *, timeout_seconds: float, max_output_bytes: int
) -> DockerCommandResult:
    process = subprocess.Popen(
        argv,
        shell=False,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
    )
    assert process.stdout is not None
    deadline = time.monotonic() + timeout_seconds
    output = bytearray()
    selector = selectors.DefaultSelector()
    os.set_blocking(process.stdout.fileno(), False)
    selector.register(process.stdout, selectors.EVENT_READ)
    try:
        while True:
            remaining_time = deadline - time.monotonic()
            if remaining_time <= 0:
                raise subprocess.TimeoutExpired(argv, timeout_seconds)
            events = selector.select(remaining_time)
            if not events:
                raise subprocess.TimeoutExpired(argv, timeout_seconds)
            chunk = os.read(
                process.stdout.fileno(),
                min(64 * 1024, max_output_bytes + 1 - len(output)),
            )
            if not chunk:
                remaining_time = deadline - time.monotonic()
                if remaining_time <= 0:
                    raise subprocess.TimeoutExpired(argv, timeout_seconds)
                return DockerCommandResult(
                    process.wait(timeout=remaining_time), bytes(output)
                )
            output.extend(chunk)
            if len(output) > max_output_bytes:
                process.kill()
                process.wait()
                return DockerCommandResult(process.returncode, bytes(output), excessive=True)
    finally:
        selector.close()
        process.stdout.close()
        if process.poll() is None:
            process.kill()
            process.wait()


def default_docker_runner() -> DockerCommandResult:
    return run_bounded_process(
        [DOCKER_BINARY, "ps", "-a", "--format", "{{.Names}}\t{{.Status}}"],
        timeout_seconds=DOCKER_TIMEOUT_SECONDS,
        max_output_bytes=MAX_DOCKER_OUTPUT_BYTES,
    )


def normalize_container_status(raw: str) -> tuple[str, str]:
    lowered = raw.lower()
    if "unhealthy" in lowered or lowered.startswith(("restarting", "dead", "exited")):
        return "critical", "container_unhealthy"
    if "health: starting" in lowered or lowered.startswith("created"):
        return "warning", "container_starting"
    if "paused" in lowered:
        return "warning", "container_paused"
    if lowered.startswith("up"):
        return "ok", ""
    return "warning", "container_state_unknown"


def bounded_age(seconds: int) -> int:
    """Eta' entro i limiti del contratto (0..86400).

    Un timer fermo da giorni non deve invalidare l'intera fotografia per un
    campo fuori range: oltre un giorno la precisione non serve piu' a nessuno.
    """
    return min(max(0, seconds), 86400)


def container_state(raw: str) -> str:
    """Stato osservabile, separato dal giudizio: la severita' la decide la policy."""
    lowered = raw.lower()
    if lowered.startswith("up"):
        return "unhealthy" if "unhealthy" in lowered else "running"
    if lowered.startswith(("exited", "dead")):
        return "stopped"
    if lowered.startswith("restarting"):
        return "restarting"
    if lowered.startswith("created") or "health: starting" in lowered:
        return "starting"
    if "paused" in lowered:
        return "paused"
    return "unknown"


def parse_docker_ps_lines(lines: list[str]) -> list[DockerContainerRow] | None:
    """Righe `nome\\tstato`, oppure None se una qualsiasi non e' interpretabile.

    Fallisce sull'intero payload e non sulla singola riga: una riga inattesa
    significa che il formato non e' quello previsto, e in quel caso nessuna
    delle altre righe merita fiducia.
    """
    if len(lines) > 1000:
        return None
    rows: list[DockerContainerRow] = []
    for line in lines:
        name, separator, raw_status = line.partition("\t")
        if (
            not separator
            or "\t" in raw_status
            or not SAFE_CONTAINER_NAME.fullmatch(name)
            or not raw_status
            or len(raw_status) > 256
        ):
            return None
        rows.append(DockerContainerRow(name, raw_status[:256]))
    return rows


def subprocess_docker_state(runner: DockerRunner) -> DockerState:
    """Modalita' storica: `docker ps` eseguito dal collector, senza memoria."""
    try:
        completed = runner()
    except (OSError, subprocess.TimeoutExpired):
        return DockerState(available=False, reason="docker_unavailable")
    if completed.returncode != 0 or completed.excessive:
        return DockerState(
            available=False,
            reason="docker_output_excessive" if completed.excessive else "docker_unavailable",
        )
    try:
        lines = completed.stdout.decode("utf-8").splitlines()
    except UnicodeDecodeError:
        return DockerState(available=False, reason="docker_output_invalid")
    rows = parse_docker_ps_lines(lines)
    if rows is None:
        return DockerState(available=False, reason="docker_output_invalid")
    return DockerState(available=True, rows=rows)


def read_docker_state_file(
    path: Path, max_age_seconds: int, *, now: datetime | None = None
) -> DockerState:
    """Stato scritto dalla unit docker-state, con controllo di eta'.

    Un file assente e uno scaduto sono due evidenze diverse: il primo dice che
    l'helper non ha mai scritto, il secondo che ha smesso di scrivere.
    """
    try:
        raw = path.read_text(encoding="utf-8")
    except (OSError, UnicodeError):
        return DockerState(available=False, reason="docker_unavailable")
    if len(raw) > MAX_DOCKER_OUTPUT_BYTES:
        return DockerState(available=False, reason="docker_output_excessive")
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError:
        return DockerState(available=False, reason="docker_output_invalid")
    if not isinstance(payload, dict) or payload.get("schema_version") != 1:
        return DockerState(available=False, reason="docker_output_invalid")
    collected_at = payload.get("collected_at")
    if not isinstance(collected_at, str):
        return DockerState(available=False, reason="docker_output_invalid")
    try:
        written = datetime.fromisoformat(collected_at)
    except ValueError:
        return DockerState(available=False, reason="docker_output_invalid")
    if written.tzinfo is None:
        return DockerState(available=False, reason="docker_output_invalid")
    age = int(((now or datetime.now(UTC)) - written).total_seconds())
    if age < 0 or age > max_age_seconds:
        return DockerState(
            available=False, reason="docker_state_stale", age_seconds=bounded_age(age)
        )
    if payload.get("available") is not True:
        # L'helper ha girato ma Docker non ha risposto: e' comunque assenza di
        # evidenza, distinta dal file mancante solo nel journal.
        return DockerState(
            available=False, reason="docker_unavailable", age_seconds=bounded_age(age)
        )
    raw_containers = payload.get("containers")
    if not isinstance(raw_containers, list) or len(raw_containers) > 1000:
        return DockerState(available=False, reason="docker_output_invalid")
    rows: list[DockerContainerRow] = []
    for item in raw_containers:
        if not isinstance(item, dict):
            return DockerState(available=False, reason="docker_output_invalid")
        name = item.get("name")
        status = item.get("status")
        memory = item.get("memory_bytes")
        if (
            not isinstance(name, str)
            or not SAFE_CONTAINER_NAME.fullmatch(name)
            or not isinstance(status, str)
            or not status
            or len(status) > 256
            or "\t" in status
            or (memory is not None and (isinstance(memory, bool) or not isinstance(memory, int) or memory < 0))
        ):
            return DockerState(available=False, reason="docker_output_invalid")
        rows.append(DockerContainerRow(name, status, memory))
    return DockerState(
        available=True,
        rows=rows,
        age_seconds=bounded_age(age),
        truncated=payload.get("truncated") is True,
    )


def read_docker(
    config: DockerConfig, provider: DockerStateProvider, *, schema_version: int = 1
) -> dict[str, object]:
    if not config.enabled:
        return {
            "status": "unknown",
            "reasons": ["docker_disabled"],
            "available": False,
            "problematic": [],
            "unmapped_problematic_count": 0,
        }
    state = provider()
    # La memoria per container esiste solo nel contratto v2: sotto v1 l'output
    # resta identico a prima, campo per campo.
    detailed = schema_version >= 2
    if not state.available:
        unavailable: dict[str, object] = {
            "status": "unknown",
            "reasons": [state.reason or "docker_unavailable"],
            "available": False,
            "problematic": [],
            "unmapped_problematic_count": 0,
        }
        if detailed:
            unavailable["containers"] = []
            unavailable["unmapped_count"] = 0
            unavailable["state_age_seconds"] = state.age_seconds
        return unavailable
    problematic: list[dict[str, str]] = []
    containers: list[dict[str, object]] = []
    unmapped_problematic = 0
    unmapped = 0
    statuses: list[str] = []
    essential_down = False
    for row in state.rows:
        policy = config.container_policies.get(row.name)
        if policy is None:
            unmapped += 1
        elif len(containers) < MAX_CONTAINER_LABELS:
            containers.append(
                {
                    "label": policy.label,
                    "memory_bytes": row.memory_bytes,
                    "state": container_state(row.status),
                    "priority": policy.priority,
                }
                if detailed
                else {"label": policy.label, "memory_bytes": row.memory_bytes}
            )
        status, reason = normalize_container_status(row.status)
        if status == "ok":
            continue
        if not detailed:
            # Semantica storica v1: ogni container problematico pesa.
            statuses.append(status)
            if policy and len(problematic) < MAX_CONTAINER_LABELS:
                problematic.append({"label": policy.label, "status": status, "reason": reason})
            else:
                unmapped_problematic += 1
            continue
        # v2: solo i servizi dichiarati essenziali concorrono alla severita'.
        # Uno opzionale fermo resta visibile in `containers` con il suo stato,
        # perche' quando riavviarlo e' una decisione, non un allarme.
        if policy is None:
            unmapped_problematic += 1
        elif policy.priority == "essential":
            essential_down = True
            statuses.append(status)
            if len(problematic) < MAX_CONTAINER_LABELS:
                problematic.append({"label": policy.label, "status": status, "reason": reason})
    result_status = combine_status(statuses) if statuses else "ok"
    reason = "essential_container_down" if detailed and essential_down else "containers_problematic"
    result: dict[str, object] = {
        "status": result_status,
        "reasons": [] if result_status == "ok" else [reason],
        "available": True,
        "problematic": problematic,
        "unmapped_problematic_count": unmapped_problematic,
    }
    if detailed:
        containers.sort(key=lambda item: (-(item["memory_bytes"] or 0), str(item["label"])))
        result["containers"] = containers
        result["unmapped_count"] = unmapped
        result["state_age_seconds"] = state.age_seconds
    return result


def service_state(supervisor: str, raw: str) -> str:
    """Stato osservabile del servizio, separato dal giudizio di priorita'.

    Ogni supervisore ha il proprio vocabolario: qui viene tradotto una volta
    sola, e la stringa grezza non arriva mai al contratto.
    """
    if supervisor == "pm2":
        return {
            "online": "running",
            "launching": "starting",
            "stopping": "stopped",
            "stopped": "stopped",
            "errored": "failed",
        }.get(raw, "unknown")
    active, _, sub = raw.partition(":")
    if sub == "auto-restart":
        return "restarting"
    return {
        # `active:exited` e' il caso normale di un oneshot con RemainAfterExit:
        # systemd lo considera su, e questa e' la sua valutazione, non la nostra.
        "active": "running",
        "reloading": "running",
        "activating": "starting",
        "deactivating": "stopped",
        "inactive": "stopped",
        "failed": "failed",
    }.get(active, "unknown")


def read_service_state_file(
    path: Path, max_age_seconds: int, *, now: datetime | None = None
) -> ServiceState:
    """Stato scritto dalla unit service-state, con controllo di eta' (ADR 012)."""
    try:
        raw = path.read_text(encoding="utf-8")
    except (OSError, UnicodeError):
        return ServiceState(available=False, reason="services_unavailable")
    if len(raw) > MAX_SERVICE_STATE_BYTES:
        return ServiceState(available=False, reason="services_output_excessive")
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError:
        return ServiceState(available=False, reason="services_output_invalid")
    if not isinstance(payload, dict) or payload.get("schema_version") != 1:
        return ServiceState(available=False, reason="services_output_invalid")
    collected_at = payload.get("collected_at")
    if not isinstance(collected_at, str):
        return ServiceState(available=False, reason="services_output_invalid")
    try:
        written = datetime.fromisoformat(collected_at)
    except ValueError:
        return ServiceState(available=False, reason="services_output_invalid")
    if written.tzinfo is None:
        return ServiceState(available=False, reason="services_output_invalid")
    age = int(((now or datetime.now(UTC)) - written).total_seconds())
    if age < 0 or age > max_age_seconds:
        return ServiceState(
            available=False, reason="services_state_stale", age_seconds=bounded_age(age)
        )
    if payload.get("available") is not True:
        return ServiceState(
            available=False, reason="services_unavailable", age_seconds=bounded_age(age)
        )
    raw_supervisors = payload.get("supervisors")
    if not isinstance(raw_supervisors, dict) or any(
        name not in SUPERVISORS or not isinstance(answered, bool)
        for name, answered in raw_supervisors.items()
    ):
        return ServiceState(available=False, reason="services_output_invalid")
    raw_services = payload.get("services")
    if not isinstance(raw_services, list) or len(raw_services) > 1000:
        return ServiceState(available=False, reason="services_output_invalid")
    rows: list[ServiceRow] = []
    for item in raw_services:
        if not isinstance(item, dict):
            return ServiceState(available=False, reason="services_output_invalid")
        supervisor = item.get("supervisor")
        name = item.get("name")
        status = item.get("status")
        restarts = item.get("restarts")
        memory = item.get("memory_bytes")
        if (
            supervisor not in SUPERVISORS
            or not isinstance(name, str)
            or not isinstance(status, str)
            or not status
            or len(status) > 64
            or not SAFE_SERVICE_KEY.fullmatch(f"{supervisor}:{name}")
            # I limiti superiori sono quelli del contratto: un valore fuori
            # range invaliderebbe l'intera fotografia per un campo accessorio.
            or any(
                value is not None
                and (
                    isinstance(value, bool)
                    or not isinstance(value, int)
                    or not 0 <= value <= maximum
                )
                for value, maximum in ((restarts, 2**31 - 1), (memory, 2**63 - 1))
            )
        ):
            return ServiceState(available=False, reason="services_output_invalid")
        rows.append(ServiceRow(str(supervisor), name, status, restarts, memory))
    return ServiceState(
        available=True,
        rows=rows,
        supervisors={str(name): value for name, value in raw_supervisors.items()},
        age_seconds=bounded_age(age),
        truncated=payload.get("truncated") is True,
    )


def read_services(config: ServicesConfig, provider: ServiceStateProvider) -> dict[str, object]:
    state = provider()
    if not state.available:
        return {
            "status": "unknown",
            "reasons": [state.reason or "services_unavailable"],
            "available": False,
            "items": [],
            "unmapped_count": 0,
            "state_age_seconds": state.age_seconds,
        }
    observed = {f"{row.supervisor}:{row.name}": row for row in state.rows}
    items: list[dict[str, object]] = []
    statuses: list[str] = []
    essential_down = False
    supervisor_missing = False
    for key, policy in config.policies.items():
        supervisor = key.split(":", 1)[0]
        row = observed.get(key)
        if row is not None:
            current = service_state(supervisor, row.status)
        elif state.supervisors.get(supervisor) is True:
            # Il supervisore ha risposto e non conosce questo servizio: e'
            # sparito, ed e' esattamente il caso che le soglie non sanno vedere.
            current = "absent"
        else:
            # Un supervisore muto non e' la prova che i suoi servizi siano
            # caduti: resta non accertato, mai un allarme sintetico.
            current = "unknown"
        items.append(
            {
                "label": policy.label,
                "supervisor": supervisor,
                "state": current,
                "priority": policy.priority,
                "restarts": row.restarts if row is not None else None,
                "memory_bytes": row.memory_bytes if row is not None else None,
            }
        )
        if current == "unknown":
            supervisor_missing = True
            statuses.append("unknown")
        elif current not in {"running", "starting"} and policy.priority == "essential":
            essential_down = True
            statuses.append("critical")
    # Le app pm2 non dichiarate sono contate perche' esistono solo se qualcuno le
    # ha create; gli unit systemd non dichiarati sono decine per costruzione e
    # contarli non direbbe nulla (ADR 012).
    unmapped = sum(
        1
        for row in state.rows
        if row.supervisor == "pm2" and f"{row.supervisor}:{row.name}" not in config.policies
    )
    result_status = combine_status(statuses)
    reasons: list[str] = []
    if essential_down:
        reasons.append("essential_service_down")
    if supervisor_missing:
        reasons.append("supervisor_unavailable")
    return {
        "status": result_status,
        "reasons": reasons,
        "available": True,
        "items": items[:MAX_SERVICE_POLICIES],
        "unmapped_count": unmapped,
        "state_age_seconds": state.age_seconds,
    }


def read_tmux_orphan_state_file(
    path: Path, max_age_seconds: int, *, now: datetime | None = None
) -> TmuxOrphanState:
    try:
        raw = path.read_text(encoding="utf-8")
    except (OSError, UnicodeError):
        return TmuxOrphanState(available=False, reason="tmux_orphans_unavailable")
    if len(raw) > MAX_TMUX_ORPHAN_STATE_BYTES:
        return TmuxOrphanState(available=False, reason="tmux_orphans_unavailable")
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError:
        return TmuxOrphanState(available=False, reason="tmux_orphans_unavailable")
    if not isinstance(payload, dict) or payload.get("schema_version") != 1:
        return TmuxOrphanState(available=False, reason="tmux_orphans_unavailable")
    collected_at = payload.get("collected_at")
    try:
        written = datetime.fromisoformat(collected_at) if isinstance(collected_at, str) else None
    except ValueError:
        written = None
    if written is None or written.tzinfo is None:
        return TmuxOrphanState(available=False, reason="tmux_orphans_unavailable")
    age = int(((now or datetime.now(UTC)) - written).total_seconds())
    if age < 0 or age > max_age_seconds:
        return TmuxOrphanState(
            available=False,
            reason="tmux_orphans_state_stale",
            age_seconds=bounded_age(age),
        )
    rows_value = payload.get("orphans")
    scanned = payload.get("scanned_scopes")
    if (
        payload.get("available") is not True
        or not isinstance(rows_value, list)
        or len(rows_value) > 1000
        or isinstance(scanned, bool)
        or not isinstance(scanned, int)
        or not 0 <= scanned <= 1000
    ):
        return TmuxOrphanState(
            available=False,
            reason="tmux_orphans_unavailable",
            age_seconds=bounded_age(age),
        )
    rows: list[TmuxOrphanRow] = []
    for item in rows_value:
        if not isinstance(item, dict) or set(item) - {"control_id"} != {
            "pane_pid", "age_seconds", "tasks", "memory_bytes", "memory_peak_bytes", "swap_bytes"
        }:
            return TmuxOrphanState(available=False, reason="tmux_orphans_unavailable")
        control_id = item.get("control_id")
        if control_id is not None and (not isinstance(control_id, str) or not re.fullmatch(r"[0-9a-f]{64}", control_id)):
            return TmuxOrphanState(available=False, reason="tmux_orphans_unavailable")
        values = [item.get(name) for name in ("tasks", "memory_bytes", "memory_peak_bytes", "swap_bytes")]
        if (
            isinstance(item.get("pane_pid"), bool)
            or not isinstance(item.get("pane_pid"), int)
            or not 1 <= item["pane_pid"] <= 2**31 - 1
            or isinstance(item.get("age_seconds"), bool)
            or not isinstance(item.get("age_seconds"), int)
            or not 0 <= item["age_seconds"] <= 2**31 - 1
            or any(value is not None and (isinstance(value, bool) or not isinstance(value, int) or value < 0) for value in values)
            or (item.get("tasks") is not None and item["tasks"] > 4096)
        ):
            return TmuxOrphanState(available=False, reason="tmux_orphans_unavailable")
        rows.append(TmuxOrphanRow(**item))
    return TmuxOrphanState(
        available=True,
        rows=rows,
        scanned_scopes=scanned,
        age_seconds=bounded_age(age),
        truncated=payload.get("truncated") is True,
    )


def read_tmux_orphans(config: TmuxOrphansConfig) -> dict[str, object]:
    state = read_tmux_orphan_state_file(Path(config.state_file or ""), config.max_age_seconds)
    if not state.available:
        return {
            "status": "unknown",
            "reasons": [state.reason or "tmux_orphans_unavailable"],
            "available": False,
            "items": [],
            "scanned_scopes": 0,
            "truncated": False,
            "state_age_seconds": state.age_seconds,
        }
    rows = [row for row in state.rows if row.age_seconds >= config.grace_seconds]
    memory_critical = any((row.memory_bytes or 0) >= config.critical_memory_bytes for row in rows)
    swap_critical = any((row.swap_bytes or 0) >= config.critical_swap_bytes for row in rows)
    reasons: list[str] = []
    if rows:
        reasons.append("tmux_orphan_detected")
    if memory_critical:
        reasons.append("tmux_orphan_memory_critical")
    if swap_critical:
        reasons.append("tmux_orphan_swap_critical")
    status = "critical" if memory_critical or swap_critical else "warning" if rows else "ok"
    return {
        "status": status,
        "reasons": reasons,
        "available": True,
        "items": [{key: value for key, value in row.__dict__.items()
                   if key != "control_id" or value is not None} for row in rows[:MAX_TMUX_ORPHANS]],
        "scanned_scopes": state.scanned_scopes,
        "truncated": state.truncated or len(rows) > MAX_TMUX_ORPHANS,
        "state_age_seconds": state.age_seconds,
    }


def collect_snapshot(
    config: CollectorConfig,
    *,
    proc_root: Path = Path("/proc"),
    statvfs: Statvfs = os.statvfs,
    docker_runner: DockerRunner = default_docker_runner,
    cpu_count: int | None = None,
    page_size: int | None = None,
    clock_ticks: int | None = None,
    sleep: Sleeper = time.sleep,
    monotonic: Clock = time.monotonic,
) -> dict[str, object]:
    started = monotonic()
    memory = read_memory(
        proc_root,
        config.thresholds,
        swap_io_config=config.swap_io_sample if config.schema_version >= 2 else None,
        sleep=sleep,
        monotonic=monotonic,
    )
    load = read_load(proc_root, config.thresholds, cpu_count if cpu_count is not None else os.cpu_count())
    filesystems = read_filesystems(config, statvfs)
    processes, samples = read_processes(
        proc_root,
        config,
        page_size=page_size or os.sysconf("SC_PAGE_SIZE"),
        clock_ticks=clock_ticks or os.sysconf("SC_CLK_TCK"),
    )
    listeners = read_listeners(proc_root, config, samples)
    state_file = config.docker.state_file
    provider: DockerStateProvider = (
        (lambda: read_docker_state_file(Path(state_file), config.docker.max_age_seconds))
        if state_file is not None
        else (lambda: subprocess_docker_state(docker_runner))
    )
    docker = read_docker(config.docker, provider, schema_version=config.schema_version)
    components = [memory, load, filesystems, processes, listeners, docker]
    services_file = config.services.state_file
    services = (
        read_services(
            config.services,
            lambda: read_service_state_file(
                Path(services_file), config.services.max_age_seconds
            ),
        )
        if services_file is not None
        else None
    )
    if services is not None:
        components.append(services)
    tmux_orphans = (
        read_tmux_orphans(config.tmux_orphans) if config.schema_version == 3 else None
    )
    if tmux_orphans is not None:
        components.append(tmux_orphans)
    reasons = fixed_reason(
        *(reason for component in components for reason in component.get("reasons", []))
    )
    return {
        "schema_version": config.schema_version,
        "collected_at": datetime.now(UTC).isoformat(),
        "duration_ms": max(0, int((monotonic() - started) * 1000)),
        "status": combine_status([str(component["status"]) for component in components]),
        "reasons": reasons,
        "memory": memory,
        "load": load,
        "filesystems": filesystems,
        "processes": processes,
        "listeners": listeners,
        "docker": docker,
        # Emesso solo se configurato: un host senza `services.state_file` non
        # deve vedere una scheda vuota che somiglia a "nessun servizio giu'".
        **({"services": services} if services is not None else {}),
        **({"tmux_orphans": tmux_orphans} if tmux_orphans is not None else {}),
    }


def write_response(payload: bytes, fd: int = 1) -> None:
    offset = 0
    while offset < len(payload):
        try:
            written = os.write(fd, payload[offset:])
        except BrokenPipeError:
            # Il consumer può chiudere una socket Accept=yes dopo aver annullato
            # il refresh. Non è un errore di raccolta e non deve lasciare la
            # one-shot systemd in stato failed.
            return
        if written <= 0:
            raise OSError("host observability response write made no progress")
        offset += written


def main() -> None:
    config_value = os.environ.get("MAC_HOST_OBSERVABILITY_CONFIG_FILE")
    if not config_value:
        raise SystemExit("host observability config is not configured")
    try:
        snapshot = collect_snapshot(load_config(Path(config_value)))
        payload = json.dumps(snapshot, separators=(",", ":")).encode("utf-8")
    except (CollectorConfigError, OSError, ValueError) as exc:
        raise SystemExit(f"host observability collector failed: {type(exc).__name__}") from exc
    if len(payload) > MAX_RESPONSE_BYTES:
        raise SystemExit("host observability collector response exceeds limit")
    write_response(payload)


if __name__ == "__main__":
    main()
