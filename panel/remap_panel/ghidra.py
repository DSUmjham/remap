"""Start, stop and inspect the pyghidra-mcp container via the Docker API.

Only the panel mounts the Docker socket; student tools run in `tools` without it.
`docker` is imported lazily so the rest of the panel doesn't need it.
"""

from __future__ import annotations

import os
from typing import Any

from . import lib

CONTAINER_NAME = "remap-pyghidra"
TOOLS_CONTAINER = "remap-tools"
LABEL = "remap.project"


def image() -> str:
    return os.environ.get("PYGHIDRA_IMAGE", "ghcr.io/clearbluejar/pyghidra-mcp:latest")


def network() -> str:
    return os.environ.get("REMAP_NETWORK", "remap_net")


def projects_volume() -> str:
    return os.environ.get("REMAP_PROJECTS_VOLUME", "remap_projects")


def client() -> Any:
    import docker  # noqa: PLC0415

    return docker.from_env()


def _find(cli: Any, name: str) -> Any | None:
    try:
        return cli.containers.get(name)
    except Exception:  # docker.errors.NotFound, or the API is unreachable
        return None


def status(cli: Any = None) -> dict:
    """{"docker": bool, "running": bool, "project": str | None, "error": str | None}"""
    try:
        cli = cli or client()
        cli.ping()
    except Exception as exc:
        return {"docker": False, "running": False, "project": None, "error": f"Docker API unavailable: {exc}"}
    box = _find(cli, CONTAINER_NAME)
    if box is None:
        return {"docker": True, "running": False, "project": None, "error": None}
    box.reload()
    return {
        "docker": True,
        "running": box.status == "running",
        "project": (box.labels or {}).get(LABEL),
        "error": None,
    }


def stop(cli: Any = None) -> None:
    cli = cli or client()
    box = _find(cli, CONTAINER_NAME)
    if box is not None:
        box.remove(force=True)
    lib.bump_generation()


def _run_analyze_headless(project: str, binary: str, opts: dict[str, str], cli: Any) -> None:
    """Run analyzeHeadless with custom import flags for a binary that needs special loader settings."""
    proj_dir = f"/projects/{project}/ghidra"
    bin_path = f"/projects/{project}/binaries/{binary}"

    # Convert our UI options to analyzeHeadless flags
    flags = []
    for key, value in opts.items():
        if key == "baseAddress":
            flags.extend(["-loader-baseAddr", value])
        else:
            flags.extend([f"-{key}", value])

    cmd = [
        "/ghidra/support/analyzeHeadless",
        proj_dir,
        project,
        "-import", bin_path,
        *flags,
    ]

    cli.containers.run(
        image(),
        command=cmd,
        entrypoint="/ghidra/support/analyzeHeadless",
        user="0:0",
        volumes={projects_volume(): {"bind": "/projects", "mode": "rw"}},
        remove=True,
    )


def start(project: str, cli: Any = None) -> str:
    """Replace the pyghidra-mcp container with one serving `project`. Returns its short id.

    If any binary has a .program-options.json file, we first run analyzeHeadless
    with the custom loader/processor/baseAddress flags so the binary can be imported.
    """
    binaries = lib.list_binaries(project)
    if not binaries:
        raise ValueError(f"project '{project}' has no binaries yet; upload one first")

    cli = cli or client()

    # Pre-import any binaries that have custom program options using analyzeHeadless
    for binary in binaries:
        opts = lib.load_program_options(project, binary)
        if opts:
            try:
                _run_analyze_headless(project, binary, opts, cli)
            except Exception as exc:
                # Continue anyway — pyghidra-mcp may still be able to handle it
                print(f"analyzeHeadless pre-import failed for {binary}: {exc}")

    cmd = lib.pyghidra_command(project, binaries)

    old = _find(cli, CONTAINER_NAME)
    if old is not None:
        old.remove(force=True)

    box = cli.containers.run(
        image(),
        command=cmd,
        name=CONTAINER_NAME,
        detach=True,
        network=network(),
        volumes={projects_volume(): {"bind": "/projects", "mode": "rw"}},
        labels={LABEL: project, "remap.managed": "true"},
        restart_policy={"Name": "unless-stopped"},
    )
    lib.set_active_project(project)
    lib.bump_generation()
    return box.short_id


def logs(tail: int = 80, cli: Any = None, name: str = CONTAINER_NAME) -> str:
    try:
        cli = cli or client()
    except Exception as exc:
        return f"(Docker API unavailable: {exc})"
    box = _find(cli, name)
    if box is None:
        return f"({name} is not running)"
    return box.logs(tail=tail).decode("utf-8", "replace")
