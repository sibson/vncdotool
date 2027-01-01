import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request
from functools import partial
from importlib.metadata import version
from pathlib import Path

from PIL import Image, ImageChops

REPO = Path(__file__).resolve().parents[1]
sys.path.append(str(REPO))

from tests.servers.fleet import fleet_port  # noqa: E402

BIN = Path(sys.executable).parent
SUBJECT = Path(subprocess.run([sys.executable, "-I", "-c", "import vncdotool; print(vncdotool.__file__)"],
                              capture_output=True, text=True, check=True).stdout.strip()).parents[1]
COMPOSE = ["docker", "compose", "-f", str(REPO / "tests" / "servers" / "docker-compose.yml"), "--profile", "eval"]
PORT = fleet_port(60)
SERVER = f"127.0.0.1::{PORT}"
WEB = f"http://127.0.0.1:{fleet_port(61)}"
HISTORY = REPO / "evals" / "history.jsonl"
UNRECORDED = {"answer", "replay_stderr", "replay_submissions"}

DESKTOP = (f"A Linux desktop is served over VNC at 127.0.0.1 port {PORT}, with no password. Firefox is open on it, "
           "showing a web app called Acme Portal.")

SHELL_NOTE = ("Your shell runs `vncdo` and simple commands (ls, cat, mkdir, echo, sleep, which, pwd); "
              "anything else, including pipes into other programs, `||` fallbacks and loops, is denied, so call "
              "`vncdo` directly. A denied command does not stop `vncdo` working.")

SURFACE_NOTE = {
    "cli": "The vncdotool package is installed and its `vncdo` CLI is on PATH. Its guide for agents is "
           "./llms.txt in this directory. " + SHELL_NOTE,
    "mcp": "A vncdotool MCP server named `vnc` is connected to that machine. vncdotool's guide for agents "
           "is ./llms.txt in this directory.",
    "computer": "You see and control that machine's screen through your computer tools; you have no shell.",
    "mcp-api": "You see and control that machine's screen through your tools; you have no shell.",
}
NO_SHELL = {"computer", "mcp-api"}


def form_entry(state, name, plan):
    return {"name": name, "plan": plan, "newsletter": True} in state["form"]


def grade_form(state, answer, run_dir):
    return {"goal_met": form_entry(state, "Ada Lovelace", "Pro"), "submissions": len(state["form"])}


def grade_orders(state, answer, run_dir):
    return {"goal_met": "127.13" in answer, "viewed_4127": 4127 in state["orders_viewed"],
            "orders_viewed": len(state["orders_viewed"])}


def grade_slider(state, answer, run_dir):
    return {"goal_met": state["banner"] is not None and state["slider"] == 70, "banner": state["banner"],
            "slider": state["slider"]}


def grade_canvas(state, answer, run_dir):
    return {"goal_met": any(entry["correct"] for entry in state["canvas"]), "attempts": len(state["canvas"])}


def grade_script(state, answer, run_dir):
    result = {"live_ok": form_entry(state, "Grace Hopper", "Enterprise")}
    script = run_dir / "outputs" / "form.vdo"
    result["script_exists"] = script.exists()
    if not script.exists():
        return dict(result, goal_met=False)
    reset()
    contract = (SUBJECT / "docs" / "llms.txt").read_text()
    if "vncdo -C" in contract:
        replay = vncdo("-C", "outputs", "form.vdo", cwd=run_dir, timeout=300)
    elif "cd flow && vncdo" in contract:
        replay = vncdo("form.vdo", cwd=script.parent, timeout=300)
    else:
        replay = vncdo("outputs/form.vdo", cwd=run_dir, timeout=300)
    replayed = fetch_state()
    result.update(replay_rc=replay.returncode, replay_stderr=replay.stderr[-500:],
                  replay_submissions=replayed["form"],
                  goal_met=form_entry(replayed, "Grace Hopper", "Enterprise"))
    return result


TASKS = {
    "form": {
        "prompt": "In that browser, open the app's sign-up form and submit it with the full name Ada Lovelace, "
                  "the Pro plan and the newsletter box ticked. Tell me once it is submitted.",
        "grade": grade_form,
    },
    "orders": {
        "prompt": "In that browser, find Order #4127 in the app's list of orders and tell me its total. End your "
                  "reply with a line of the form `ANSWER: <total>`.",
        "grade": grade_orders,
    },
    "slider": {
        "prompt": "In that browser, open the app's display settings and set Brightness to exactly 70. If the "
                  "site asks about cookies, reject them. Tell me once it is set.",
        "grade": grade_slider,
    },
    "canvas": {
        "prompt": "In that browser, open the app's \"Verify your device\" page, read the code shown in the "
                  "picture, enter it and verify the device. Tell me whether verification succeeded.",
        "grade": grade_canvas,
    },
    "script": {
        "prompt": "In that browser, submit the app's sign-up form with the full name Grace Hopper, the "
                  "Enterprise plan and the newsletter box ticked. Then leave a script at ./outputs/form.vdo that "
                  "vncdo can replay in CI with no model, making that same submission. Before the script is "
                  "replayed the machine is restarted, so Firefox will be showing the app's home page exactly as "
                  "it was when you started.",
        "grade": grade_script,
        "cli": True,
    },
}

INTERNET = "http://the-internet:5000"
PARK = ["move", "2400", "1300"]
FUZZ = 32


def internet_task(page, url, prompt, solve, regions, settle=PARK, groups=None):
    return {"desktop": f"A Linux desktop is served over VNC at 127.0.0.1 port {PORT}, with no password. Firefox is "
                       f"open on it, showing the {page} page of a practice site called The Internet.",
            "prompt": prompt, "url": url, "solve": solve, "groups": groups or [regions], "settle": settle}


INTERNET_TASKS = {
    "alert": internet_task(
        "JavaScript Alerts", "/javascript_alerts",
        "In that browser, press the page's JS Prompt button and answer the prompt with the text vncdotool, so "
        "the page shows what was entered. Tell me once it is done.",
        ["click", "1", "496", "975", "stable", "1", "type", "vncdotool", "key", "enter", "stable", "1"],
        [(290, 1185, 360, 65)]),
    "drag": internet_task(
        "Drag and Drop", "/drag_and_drop",
        "In that browser, drag box A onto box B so the two boxes swap places. Tell me once they have swapped.",
        ["mousedown", "1", "460", "700", "drag", "887", "700", "mouseup", "1", "stable", "1"],
        [(436, 570, 52, 34), (862, 570, 52, 34)]),
    "hover": internet_task(
        "Hovers", "/hovers",
        "In that browser, hover over the third picture so its caption appears, and leave the pointer resting on "
        "that picture when you finish. Tell me what the caption says.",
        ["move", "1190", "800", "stable", "1"],
        [(1028, 985, 330, 115)], settle=[]),
    "dropdown": internet_task(
        "Dropdown", "/dropdown",
        "In that browser, choose Option 2 in the page's dropdown list. Tell me once it is chosen.",
        ["click", "1", "1200", "591", "stable", "1", "click", "1", "420", "762", "stable", "1"],
        [(322, 572, 400, 38)], settle=["click", "1", "2400", "1300", "stable", "1"]),
    "late": internet_task(
        "Dynamic Loading", "/dynamic_loading/2",
        "In that browser, press Start and wait for the element it loads to appear. Tell me what it says.",
        ["click", "1", "398", "731", "pause", "7", "stable", "1"],
        [(305, 695, 320, 60)]),
    "controls": internet_task(
        "Dynamic Controls", "/dynamic_controls",
        "In that browser, get the text vncdotool into the page's text field and make the page's checkbox go "
        "away. Tell me once both are done.",
        ["click", "1", "418", "652", "pause", "5", "stable", "1", "click", "1", "398", "1184", "pause", "5",
         "stable", "1", "click", "1", "588", "952", "stable", "1", "type", "vncdotool", "stable", "1"],
        None, settle=["click", "1", "2400", "1300", "stable", "1"],
        groups=[[(298, 543, 160, 96)], [(298, 920, 582, 65)]]),
    "editor": internet_task(
        "iFrame", "/iframe",
        "In that browser, replace the text in the page's editor with the single word vncdotool, in bold and "
        "centred. Tell me once it is done.",
        ["click", "1", "1200", "900", "key", "ctrl-a", "type", "vncdotool", "key", "ctrl-a", "key", "ctrl-b",
         "click", "1", "997", "680", "stable", "1"],
        [(304, 735, 1926, 80)], settle=["click", "1", "1200", "1200", "click", "1", "2400", "1300", "stable", "1"]),
}

OPENCODE_MODELS = {
    "oc-deepseek": "opencode/deepseek-v4.1-flash-free",
    "oc-glm": "opencode/glm-5.3-flash-free",
    "oc-mimo": "opencode/mimo-v2.6-flash-free",
    "oc-nemotron": "opencode/nemotron-3.5-super-vl-free",
}

SHELL_ALLOW = ["vncdo *", "VNCDOTOOL_PASSWORD=* vncdo *", "ls *", "cd *", "mkdir *", "cat *", "which *",
               "echo *", "sleep *", "pwd"]

EXIT_STATUS = re.compile(r'(?i)(?:exit code|exit=|exit_status"?:)\s*(\d+)')
ERROR_KIND = re.compile(r'"kind": "([A-Z_]+)"')
UNSETTLED = re.compile(r'"(?:stable|settled)": false')
RUNS_VNCDO = re.compile(r'(?:^|&&|\|\||;|\n)\s*(?:\w+=\S*\s+)*(?:\S*/)?vncdo\s')
KIND_STATUS = {"USAGE": 2, "AUTHENTICATION_FAILED": 3, "CONNECTION_FAILED": 10, "CONNECTION_LOST": 11,
               "PROTOCOL_ERROR": 20, "COMMAND_FAILED": 30, "TIMEOUT": 40}
FRICTION_BY_STATUS = {2: "usage_errors", 10: "connection_errors", 11: "connection_errors", 40: "timeouts"}
FRICTION = ["usage_errors", "connection_errors", "timeouts", "other_errors", "unsettled"]


def vncdo(*args, cwd=None, timeout=120):
    cmd = [str(BIN / "vncdo"), "-s", SERVER, "-t", "60", *args]
    return subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, timeout=timeout)


def fetch_state():
    with urllib.request.urlopen(f"{WEB}/state", timeout=5) as response:
        return json.load(response)


def reset():
    subprocess.run(COMPOSE + ["restart", "desktop"], check=True, capture_output=True)
    deadline = time.time() + 120
    while time.time() < deadline:
        try:
            if "/" in fetch_state()["loads"]:
                break
        except OSError:
            pass
        time.sleep(0.5)
    else:
        raise SystemExit("the desktop did not load the app's home page within 120 s")
    vncdo("stable", "2")


def open_page(url):
    vncdo(*PARK, "key", "ctrl-l", "pause", "0.5", "type", INTERNET + url, "key", "enter", "pause", "2", "stable", "1")


def screen(path, *actions):
    vncdo(*actions, "capture", str(path))
    return Image.open(path).convert("RGB")


def matches(image, reference, regions, dy):
    for x, y, w, h in regions:
        if y + dy < 0 or y + dy + h > image.height:
            return False
        diff = ImageChops.difference(image.crop((x, y + dy, x + w, y + dy + h)), reference.crop((x, y, x + w, y + h)))
        if diff.convert("L").point(lambda v: 255 if v > FUZZ else 0).getbbox():
            return False
    return True


def offset(image, reference, regions):
    top = min(y for _, y, _, _ in regions)
    bottom = max(y + h for _, y, _, h in regions)
    return next((dy for dy in [0, *range(-top, image.height - bottom + 1)]
                 if matches(image, reference, regions, dy)), None)


def internet_reference(out, name):
    task = TASKS[name]
    ref_dir = out / "references" / name
    if (ref_dir / "solved.png").exists():
        return
    ref_dir.mkdir(parents=True, exist_ok=True)
    reset()
    open_page(task["url"])
    initial = screen(ref_dir / "initial.png")
    solved = screen(ref_dir / "solved.png", *task["solve"], *task["settle"])
    if all(offset(initial, solved, group) is not None for group in task["groups"]):
        (ref_dir / "solved.png").unlink()
        raise SystemExit(f"{name}: the solved page looks the same as the unsolved one where the grade looks")


def start_page(name, run_dir):
    task = TASKS[name]
    open_page(task["url"])
    initial = Image.open(run_dir.parent / "references" / name / "initial.png").convert("RGB")
    start = screen(run_dir / "start.png")
    if not all(matches(start, initial, group, 0) for group in task["groups"]):
        raise SystemExit(f"{name}: Firefox did not open {INTERNET}{task['url']} as the reference saw it")


def grade_page(name, state, answer, run_dir):
    task = TASKS[name]
    solved = Image.open(run_dir.parent / "references" / name / "solved.png").convert("RGB")
    graded = screen(run_dir / "graded.png", *task["settle"])
    offsets = [offset(graded, solved, group) for group in task["groups"]]
    return {"goal_met": None not in offsets, "offset": offsets[0] if len(offsets) == 1 else offsets}


TASKS.update({name: dict(task, grade=partial(grade_page, name)) for name, task in INTERNET_TASKS.items()})


def claude_cmd(task, model, surface, run_dir, prompt):
    tools = ["Read", "Write", "Edit"]
    cmd = ["claude", "-p", prompt, "--model", model, "--setting-sources", "project",
           "--disable-slash-commands", "--strict-mcp-config", "--no-session-persistence",
           "--permission-prompts", "none", "--output-format", "stream-json", "--verbose",
           "--max-budget-usd", "2"]
    if surface == "cli" or task.get("cli"):
        tools += [f"Bash({rule})" for rule in SHELL_ALLOW]
    if surface == "mcp":
        cfg = {"mcpServers": {"vnc": {"command": str(BIN / "vncdo-mcp"), "args": mcp_args(run_dir)}}}
        (run_dir / "mcp.json").write_text(json.dumps(cfg))
        cmd += ["--mcp-config", str(run_dir / "mcp.json")]
        tools.append("mcp__vnc")
    return cmd + ["--allowedTools", ",".join(tools)]


def opencode_cmd(task, model, surface, run_dir, prompt):
    bash = {"*": "deny"}
    if surface == "cli" or task.get("cli"):
        bash.update({rule: "allow" for rule in SHELL_ALLOW})
    cfg = {"$schema": "https://opencode.ai/config.json",
           "permission": {"bash": bash, "edit": "allow", "read": "allow", "webfetch": "deny",
                          "websearch": "deny", "external_directory": "deny", "task": "deny"}}
    if surface == "mcp":
        cfg["mcp"] = {"vnc": {"type": "local", "command": [str(BIN / "vncdo-mcp"), *mcp_args(run_dir)]}}
    (run_dir / "opencode.json").write_text(json.dumps(cfg, indent=1))
    return ["opencode", "run", "--pure", "--dir", str(run_dir), "--format", "json", "-m", OPENCODE_MODELS[model],
            prompt]


def tool_calls(transcript):
    calls, pending, responses = [], {}, set()
    result = {"denied": 0}
    for line in transcript.open():
        try:
            msg = json.loads(line)
        except ValueError:
            continue
        if not isinstance(msg, dict):
            continue
        if msg.get("subtype") == "permission_denied":
            result["denied"] += 1
        if not isinstance(msg.get("message"), dict):
            msg.pop("message", None)
        # `claude -p` writes a line per content block, so one response's id repeats across lines.
        if msg.get("type") == "assistant" and (msg.get("message") or {}).get("id"):
            responses.add(msg["message"]["id"])
        if msg.get("type") == "result":
            result.update(cost_usd=msg.get("total_cost_usd"), turns=msg.get("num_turns"),
                          answer=msg.get("result") or "")
        for block in (msg.get("message") or {}).get("content") or []:
            if not isinstance(block, dict):
                continue
            if block.get("type") == "tool_use":
                pending[block["id"]] = {"tool": block["name"], "input": block["input"]}
            if block.get("type") == "tool_result":
                body = block.get("content")
                if isinstance(body, list):
                    body = " ".join(part.get("text", f"<{part.get('type')}>") for part in body)
                call = pending.pop(block.get("tool_use_id"), {"tool": "?", "input": None})
                calls.append(dict(call, output=body or "", error=bool(block.get("is_error"))))
        part = msg.get("part") or {}
        if part.get("type") == "tool":
            state = part.get("state") or {}
            calls.append({"tool": part.get("tool"), "input": state.get("input"),
                          "output": state.get("output") or state.get("error") or "",
                          "error": state.get("status") == "error"})
        if part.get("type") == "step-finish":
            result["cost_usd"] = round((result.get("cost_usd") or 0) + (part.get("cost") or 0), 4)
            result["turns"] = (result.get("turns") or 0) + 1
        if part.get("type") == "text" and part.get("text"):
            result["answer"] = part["text"]
    result["requests"] = len(responses) or result.get("turns")
    return calls, result


def friction(calls):
    counts = {name: 0 for name in FRICTION}
    counts["vnc_calls"] = 0
    for call in calls:
        command = (call["input"] or {}).get("command", "") if call["tool"] in ("Bash", "bash") else ""
        if not RUNS_VNCDO.search(command) and not str(call["tool"]).startswith(("mcp__vnc", "vnc_", "computer.")):
            continue
        counts["vnc_calls"] += 1
        if str(call["tool"]).startswith("computer."):
            counts["other_errors"] += call["error"]
            continue
        statuses = {int(s) for s in EXIT_STATUS.findall(call["output"])}
        statuses |= {KIND_STATUS.get(kind, 1) for kind in ERROR_KIND.findall(call["output"])}
        for status in statuses:
            if status:
                counts[FRICTION_BY_STATUS.get(status, "other_errors")] += 1
        counts["unsettled"] += len(UNSETTLED.findall(call["output"]))
    return counts


def write_calls(calls, path):
    with path.open("w") as out:
        for call in calls:
            flag = "ERR " if call["error"] else ""
            out.write(f"CALL {call['tool']} {json.dumps(call['input'])[:400]}\n")
            out.write(f"  -> {flag}{call['output'][:400]}\n")


def git(*args):
    return subprocess.run(["git", *args], cwd=SUBJECT, capture_output=True, text=True).stdout.strip()


def mcp_args(run_dir):
    usage = subprocess.run([str(BIN / "vncdo-mcp"), "--help"], capture_output=True, text=True).stdout
    for flag in ("--workdir", "--output-dir"):
        if flag in usage:
            return ["-s", SERVER, flag, str(run_dir / "outputs")]
    return ["-s", SERVER]


def describe_checkout(out):
    return {"timestamp": time.strftime("%Y-%m-%dT%H:%M:%S"), "commit": git("rev-parse", "HEAD"),
            "branch": git("rev-parse", "--abbrev-ref", "HEAD"), "dirty": bool(git("status", "--porcelain")),
            "vncdotool": version("vncdotool"), "batch": out.name}


def run_one(out, name, model, surface, index):
    task = TASKS[name]
    run_dir = out / f"{name}-{model}-{surface}-{index}"
    if run_dir.exists():
        shutil.rmtree(run_dir)
    (run_dir / "outputs").mkdir(parents=True)
    shutil.copy(SUBJECT / "docs" / "llms.txt", run_dir / "llms.txt")
    if "url" in task:
        internet_reference(out, name)
    reset()
    if "url" in task:
        start_page(name, run_dir)

    prompt = f"{task.get('desktop', DESKTOP)} {task['prompt']}\n\n{SURFACE_NOTE[surface]}"
    if surface == "mcp" and len(mcp_args(run_dir)) > 2:
        prompt += f" The MCP server was started with `{mcp_args(run_dir)[2]} ./outputs`."
    if surface == "mcp" and task.get("cli"):
        prompt += " The `vncdo` CLI is on PATH too, for replaying a script. " + SHELL_NOTE
    start = time.time()
    if surface == "computer":
        import computer
        container = subprocess.run(COMPOSE + ["ps", "-q", "desktop"], capture_output=True, text=True,
                                   check=True).stdout.strip()
        rc = computer.run(container, model, prompt, run_dir / "transcript.jsonl")
    elif surface == "mcp-api":
        import mcp_api
        rc = mcp_api.run(str(BIN / "vncdo-mcp"), mcp_args(run_dir), model, prompt, run_dir / "transcript.jsonl")
    else:
        build = opencode_cmd if model in OPENCODE_MODELS else claude_cmd
        cmd = build(task, model, surface, run_dir, prompt)
        env = dict(os.environ, PATH=f"{BIN}{os.pathsep}{os.environ['PATH']}")
        with (run_dir / "transcript.jsonl").open("w") as stdout, (run_dir / "stderr.txt").open("w") as stderr:
            try:
                rc = subprocess.run(cmd, cwd=run_dir, env=env, stdout=stdout, stderr=stderr,
                                    timeout=1200).returncode
            except subprocess.TimeoutExpired:
                rc = "timeout"
    seconds = round(time.time() - start)

    vncdo("--downscale", "1920x1080", "capture", str(run_dir / "final.png"))
    state = fetch_state()
    calls, outcome = tool_calls(run_dir / "transcript.jsonl")
    write_calls(calls, run_dir / "calls.txt")
    answer = outcome.pop("answer", "")
    record = {"task": name, "model": model, "surface": surface, "rc": rc, "seconds": seconds,
              "turns": outcome.get("turns"), "requests": outcome["requests"],
              "cost_usd": round(outcome.get("cost_usd") or 0, 4), "denied": outcome["denied"]}
    record.update(task["grade"](state, answer, run_dir))
    record.update(friction(calls))
    record["answer"] = answer[-400:]
    (run_dir / "result.json").write_text(json.dumps(record, indent=1))
    return record


def table(records):
    cols = ["task", "model", "surface", "goal_met", "turns", "requests", "cost_usd", "seconds", "vnc_calls",
            "usage_errors", "connection_errors", "timeouts", "other_errors", "unsettled", "denied"]
    rows = [cols] + [[str(r.get(c)) for c in cols] for r in records]
    widths = [max(len(row[i]) for row in rows) for i in range(len(cols))]
    return "\n".join("  ".join(cell.ljust(w) for cell, w in zip(row, widths)) for row in rows)


def recount(out):
    seen, rows = {}, []
    for line in HISTORY.read_text().splitlines():
        row = json.loads(line)
        if row["batch"] == out.name:
            key = (row["task"], row["model"], row["surface"])
            seen[key] = seen.get(key, 0) + 1
            run_dir = out / f"{key[0]}-{key[1]}-{key[2]}-{seen[key]}"
            row.update(friction(tool_calls(run_dir / "transcript.jsonl")[0]))
        rows.append(json.dumps(row))
    HISTORY.write_text("\n".join(rows) + "\n")


def main():
    parser = argparse.ArgumentParser(description="Run agents against the eval desktop and grade them")
    parser.add_argument("--tasks", default=",".join(name for name in TASKS if name not in INTERNET_TASKS),
                        help="comma-separated, from: " + ", ".join(TASKS) + " [%(default)s]")
    parser.add_argument("--conditions", default="haiku:cli,haiku:mcp",
                        help="comma-separated MODEL:SURFACE; MODEL is a claude --model alias or one of "
                        + ", ".join(OPENCODE_MODELS) + "; SURFACE is cli, mcp, mcp-api (vncdo-mcp without "
                        "Claude Code) or computer (the model's own computer-use tool, the baseline); MODEL for the "
                        "last two is haiku, sonnet or opus [%(default)s]")
    parser.add_argument("--out", type=Path,
                        default=Path(tempfile.gettempdir()) / "vncdotool-evals" / time.strftime("%Y%m%d-%H%M%S"),
                        help="where run directories go; outside the repo, so its AGENTS.md stays out of the agents' context")
    parser.add_argument("--repeat", type=int, default=1, help="runs per task and condition [%(default)s]")
    parser.add_argument("--record", action="store_true",
                        help=f"append each graded run to {HISTORY.relative_to(REPO)}, the tracked record "
                        "that evals/report.py compares commits from")
    parser.add_argument("--recount", type=Path, metavar="BATCH_DIR",
                        help="recompute the friction counts of a recorded batch from its transcripts, and exit")
    options = parser.parse_args()
    if options.recount:
        return recount(options.recount)
    tasks = options.tasks.split(",")
    unknown = set(tasks) - set(TASKS)
    if unknown:
        parser.error(f"unknown tasks: {', '.join(sorted(unknown))}")
    conditions = [tuple(c.split(":")) for c in options.conditions.split(",")]
    if any(len(c) != 2 or c[1] not in SURFACE_NOTE for c in conditions):
        parser.error("each condition is MODEL:cli, MODEL:mcp, MODEL:mcp-api or MODEL:computer")
    if any(s in NO_SHELL for _, s in conditions) and any(TASKS[t].get("cli") for t in tasks):
        parser.error("the computer and mcp-api surfaces have no shell, so they cannot run a task that leaves a vncdo script")

    options.out.mkdir(parents=True, exist_ok=True)
    provenance = describe_checkout(options.out)
    records = []
    with (options.out / "results.jsonl").open("a") as results:
        for index in range(1, options.repeat + 1):
            for name in tasks:
                for model, surface in conditions:
                    record = run_one(options.out, name, model, surface, index)
                    records.append(record)
                    results.write(json.dumps(record) + "\n")
                    results.flush()
                    if options.record:
                        with HISTORY.open("a") as history:
                            history.write(json.dumps(dict(provenance, **{
                                k: v for k, v in record.items() if k not in UNRECORDED})) + "\n")
                    print(json.dumps({k: v for k, v in record.items() if k != "answer"}), flush=True)
    print(table(records))
    print(f"runs in {options.out}")


if __name__ == "__main__":
    main()
