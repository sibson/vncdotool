#!/usr/bin/env python3
import json
import os
import random
import re
import socket
import subprocess
import sys
from pathlib import Path
from typing import List, Optional

REPO = Path(__file__).resolve().parents[2]
COMPOSE_FILE = REPO / "tests" / "servers" / "docker-compose.yml"
ENV = Path("tests", "servers", ".env")
DEFAULT_BLOCK = "59"
# Ports 20000 to 29999 are below the default ephemeral ranges, which start at
# 32768 on Linux and 49152 on macOS.
WORKTREE_BLOCKS = range(200, 300)
PORT_PROBE_TIMEOUT = 1.0


def read_block(env_file: Path) -> str:
    if not env_file.exists():
        return ""
    match = re.search(r"^FLEET_PORTS=(\d+)$", env_file.read_text(), re.MULTILINE)
    return match[1] if match else ""


BLOCK = os.environ.get("FLEET_PORTS", read_block(REPO / ENV))
PROJECT = f"vncdo-test-servers-{BLOCK}" if BLOCK else "vncdo-test-servers"


def fleet_port(number: int) -> int:
    return int(f"{BLOCK or DEFAULT_BLOCK}{number:02}")


def container_name(service: str) -> str:
    return f"{PROJECT}-{service}-1"


def port_open(host: str, port: int, timeout: float = PORT_PROBE_TIMEOUT) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def output(*argv: str) -> str:
    return subprocess.run(argv, stdout=subprocess.PIPE, text=True, check=True).stdout


def unclaimed(repo: Path = REPO) -> bool:
    linked = (repo / ".git").is_file()
    return linked and not (repo / ENV).exists() and "FLEET_PORTS" not in os.environ


def claim(repo: Path = REPO) -> None:
    if not unclaimed(repo):
        return
    listing = output("git", "-C", str(repo), "worktree", "list", "--porcelain")
    trees = re.findall(r"^worktree (.+)$", listing, re.MULTILINE)
    claimed = {read_block(tree / ENV) for tree in map(Path, trees)}
    block = random.choice([n for n in WORKTREE_BLOCKS if str(n) not in claimed])
    (repo / ENV).write_text(f"FLEET_PORTS={block}\n")


def holder(port: int, service: str) -> Optional[str]:
    if not port_open("127.0.0.1", port):
        return None
    container = output(
        "docker", "ps", "--filter", f"publish={port}",
        "--format", '{{.Names}} {{.Label "com.docker.compose.project.working_dir"}}',
    ).strip()  # fmt: skip
    if not container:
        return "a process outside Docker"
    name, _, started_from = container.partition(" ")
    # Compose puts its project label on the images it builds, so a container
    # started by hand from one of them carries this fleet's label too.
    if name == container_name(service):
        return None
    return f"container {name}" + (f", started from {started_from}" if started_from else "")


def check() -> int:
    config = json.loads(
        output("docker", "compose", "-f", str(COMPOSE_FILE), "config", "--format", "json")
    )
    taken = False
    for service, definition in config["services"].items():
        for mapping in definition["ports"]:
            held_by = holder(int(mapping["published"]), service)
            if held_by:
                taken = True
                print(f"port {mapping['published']} ({service}) is taken by {held_by}")
    if taken and BLOCK:
        print(f"delete {REPO / ENV} to have another block picked")
    return int(taken)


def main(argv: List[str]) -> int:
    if argv[1:] == ["claim"]:
        claim()
        return 0
    return check()


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
