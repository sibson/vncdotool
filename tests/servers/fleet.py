#!/usr/bin/env python3
import json
import os
import random
import re
import socket
import subprocess
import sys
from pathlib import Path
from typing import Iterator, List, Optional, Set

ENV_FILE = Path(__file__).resolve().with_name(".env")
COMPOSE_FILE = ENV_FILE.with_name("docker-compose.yml")
REPO = ENV_FILE.parents[2]
DEFAULT_BLOCK = "59"
WORKTREE_BLOCKS = range(200, 300)


def read_block(env_file: Path) -> str:
    if not env_file.exists():
        return ""
    match = re.search(r"^FLEET_PORTS=(\d+)$", env_file.read_text(), re.MULTILINE)
    return match[1] if match else ""


BLOCK = os.environ.get("FLEET_PORTS", read_block(ENV_FILE))
PROJECT = f"vncdo-test-servers-{BLOCK}" if BLOCK else "vncdo-test-servers"


def fleet_port(number: int) -> int:
    return int(f"{BLOCK or DEFAULT_BLOCK}{number:02}")


def output(*argv: str) -> str:
    return subprocess.run(argv, cwd=REPO, stdout=subprocess.PIPE, text=True, check=True).stdout


def claim(repo: Path = REPO) -> None:
    env_file = repo / ENV_FILE.relative_to(REPO)
    listing = output("git", "-C", str(repo), "worktree", "list", "--porcelain")
    main, *linked = [Path(path) for path in re.findall(r"^worktree (.+)$", listing, re.MULTILINE)]
    if repo == main or env_file.exists():
        return
    claimed: Set[str] = {read_block(tree / ENV_FILE.relative_to(REPO)) for tree in linked}
    block = random.choice([n for n in WORKTREE_BLOCKS if str(n) not in claimed])
    env_file.write_text(f"FLEET_PORTS={block}\n")


def holder(port: int, service: str) -> Optional[str]:
    try:
        socket.create_connection(("127.0.0.1", port), timeout=1).close()
    except OSError:
        return None
    container = output(
        "docker", "ps", "--filter", f"publish={port}",
        "--format", '{{.Names}} {{.Label "com.docker.compose.project.working_dir"}}',
    ).strip()  # fmt: skip
    if not container:
        return "a process outside Docker"
    name, _, started_from = container.partition(" ")
    if name == f"{PROJECT}-{service}-1":
        return None
    return f"container {name}" + (f", started from {started_from}" if started_from else "")


def taken_ports() -> Iterator[str]:
    config = json.loads(
        output("docker", "compose", "-f", str(COMPOSE_FILE), "config", "--format", "json")
    )
    for service, definition in config["services"].items():
        for mapping in definition["ports"]:
            held_by = holder(int(mapping["published"]), service)
            if held_by:
                yield f"port {mapping['published']} ({service}) is taken by {held_by}"


def main(argv: List[str]) -> int:
    if argv[1:] == ["claim"]:
        claim()
        return 0
    taken = list(taken_ports())
    for message in taken:
        print(message, file=sys.stderr)
    if taken and BLOCK:
        print(f"delete {ENV_FILE} to have another block picked", file=sys.stderr)
    return 1 if taken else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
