import argparse
import json
import os
import random
import re
import shutil
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from statistics import mean

CONDS = "AB"
LABELS = "STUVWXYZ"
FIX_TOOLS = "Read Edit Write Glob Grep Bash(uv run *) Bash(make *) Bash(git diff *) Bash(git status *) Bash(ls *)"
Q_TOOLS = "Read Glob Grep"
FIX_SUFFIX = ("\n\nFix this in the checkout in the current directory, with a unit test for it, "
              "and run the relevant unit tests. Do not commit, push or open a pull request.")
Q_SUFFIX = ("\n\nAnswer from this repository's code and docs, in under 150 words, "
            "naming the functions or classes involved. Do not edit any files.")
GRADE = (
    "You are grading {n} answers to one question about the repository in the current directory. "
    "Check every claim in each answer against the code itself, not against any prose doc. "
    "An answer may cite a doc file that is absent from this checkout: ignore every citation of a doc, "
    "and judge only what the answer says about the code's behaviour. "
    "Grade each answer on its own; do not rank them against each other.\n\n"
    "Question: {q}\n\n{answers}\n\n"
    "For each answer give a score of 0 (wrong or misses the main point), 1 (partly right, or right with a wrong claim) "
    "or 2 (right and complete), and list each claim the code contradicts. Reply with only JSON:\n"
    '{{{keys}, "reference": "the correct answer in under 80 words"}}'
)
REVIEW = (
    "You are reviewing {n} changes, each made by a different agent from the task below, against the commit before "
    "the reference change, which is the current directory. The reference diff is how the maintainers did it; another "
    "design that meets the task is as good. Grade each change on its own; do not rank them against each other.\n\n"
    "Task:\n{task}\n\nPlaces the task has to change:\n{places}\n\nReference diff:\n{reference}\n\n{diffs}\n\n"
    "For each change, go through the places one at a time and look in its diff for each. `missed` lists the number of "
    "every place the change leaves undone or does only in part: docs, specs and help text count as much as code, and "
    "a change that works is not excused a place it skipped. `broken` lists each thing the change makes behave wrongly, "
    "or each rule of the surrounding code it breaks so that something fails; leave out style, test layout, missing "
    "tests and changelog wording. Reply with only JSON:\n{{{keys}}}"
)
SITE_DIRS = ("vncdotool", "docs", "specs")
METRICS = {
    "fix": (("failing PR tests", "fails", -1), ("places changed", "places", 1), ("things broken", "broken", -1),
            ("site recall", "site_recall", 1), ("cost $", "cost", -1), ("turns", "turns", -1)),
    "question": (("score, of 2", "score", 1), ("wrong claims", "wrong", -1), ("cost $", "cost", -1),
                 ("turns", "turns", -1)),
}
TITLES = {"fix": "Fixes", "question": "Questions"}
RESAMPLES = 5000


def number(row, field):
    value = row.get(field)
    return len(value) if isinstance(value, list) else value


def difference(cells, pick=lambda values: values):
    return mean(mean(mean(pick(arms["A"])) - mean(pick(arms["B"])) for arms in task.values()) for task in cells)


def interval(cells):
    rng = random.Random(0)
    draws = sorted(difference(rng.choices(cells, k=len(cells)), lambda values: rng.choices(values, k=len(values)))
                   for _ in range(RESAMPLES))
    return draws[int(RESAMPLES * 0.025)], draws[int(RESAMPLES * 0.975)]


def table(header, rows):
    print("| " + " | ".join(header) + " |")
    print("|" + "---|" * len(header))
    for row in rows:
        print("| " + " | ".join(str(x) for x in row) + " |")
    print()


class Eval:
    def __init__(self, tasks, src, out, inject=False, runs=3):
        self.t = json.loads(Path(tasks).read_text())
        self.src = Path(src).resolve()
        self.inject = inject
        self.runs = range(1, runs + 1)
        self.wt = Path(out) / "wt"
        self.out = Path(out) / "results"
        common = Path(self.git("rev-parse", "--path-format=absolute", "--git-common-dir").strip())
        self.settings = json.dumps({"permissions": {"deny": [f"Read(/{common.parent}/**)"]}})

    def git(self, *args, cwd=None):
        return subprocess.run(["git", "-C", str(cwd or self.src), *args], check=True, capture_output=True, text=True).stdout

    def make(self, name, rev, cond):
        path = self.wt / f"{name}-{cond}"
        if path.exists():
            return
        path.mkdir()
        tree = subprocess.run(["git", "-C", str(self.src), "archive", rev], check=True, capture_output=True).stdout
        subprocess.run(["tar", "-x", "-C", str(path)], input=tree, check=True)
        if cond[0] in CONDS:
            self.place_doc(path, rev, cond)
        self.git("init", "-q", cwd=path)
        self.git("add", "-A", cwd=path)
        self.git("-c", "core.hooksPath=/dev/null", "commit", "-q", "-m", "Project", cwd=path)

    def drop_paragraphs(self, file, word):
        paragraphs = file.read_text().split("\n\n")
        kept = [x for x in paragraphs if word not in x]
        file.write_text("\n\n".join(kept))
        return len(paragraphs) - len(kept)

    def place_doc(self, path, rev, cond):
        for excluded in self.t.get("exclude", []):
            if (path / excluded).exists():
                shutil.rmtree(path / excluded)
        doc = path / self.t["doc_path"]
        name = "AGENTS.md" if (path / "AGENTS.md").exists() else "CLAUDE.md"
        guide = path / name
        text = guide.read_text() if guide.exists() else ""
        if cond[0] == "A" and not doc.exists():
            doc.parent.mkdir(parents=True, exist_ok=True)
            doc.write_text(self.git("show", f"{self.t['doc_rev']}:{self.t['doc_path']}"))
            if self.t["pointer_marker"] not in text:
                guide.write_text(text + self.t["pointer"])
        for file in self.t.get("drop_paragraphs", []):
            if (path / file).exists():
                self.drop_paragraphs(path / file, doc.name)
        if cond[0] == "B":
            if doc.exists():
                dropped = self.drop_paragraphs(guide, doc.name)
                assert dropped == 1, f"{name} at {rev}: not one pointer to {doc.name}"
                doc.unlink()
                for file, old, new in self.t["mentions"]:
                    text = (path / file).read_text()
                    assert old in text, f"{file} at {rev} does not hold {old!r}"
                    (path / file).write_text(text.replace(old, new))
            left = [str(x) for x in path.rglob("*") if x.is_file() and doc.stem.encode() in x.read_bytes()]
            assert not left, f"still mention {doc.stem}: {left}"

    def setup(self):
        self.wt.mkdir(parents=True, exist_ok=True)
        for f in self.t["fixes"]:
            for m in self.t["models"]:
                for c in CONDS:
                    for n in self.runs:
                        self.make(f"{f['id']}-{m}", f["base"], f"{c}-r{n}")
            self.make(f["id"], f["base"], "base")
            self.make(f["id"], f["fix"], "fix")
        for c in CONDS:
            self.make("q", self.t["question_rev"], c)

    def finished(self, name):
        if not (self.out / f"{name}.jsonl").exists():
            return False
        r = self.result(self.events(name))
        return bool(r) and (not r.get("is_error") or r.get("subtype") in ("error_max_budget_usd", "error_timeout"))

    def run_one(self, job):
        name, cond, cwd, prompt, tools, model = job
        out = self.out / f"{name}.jsonl"
        if self.finished(name):
            return name, "cached"
        if tools == FIX_TOOLS:
            (self.out / f"{name}.diff").unlink(missing_ok=True)
            self.git("reset", "-q", "--hard", cwd=cwd)
            self.git("clean", "-fdq", cwd=cwd)
        cmd = ["claude", "-p", prompt, "--model", model, "--output-format", "stream-json", "--verbose",
               "--permission-mode", "dontAsk", "--allowedTools", tools, "--settings", self.settings,
               "--no-session-persistence", "--max-budget-usd", "4"]
        if self.inject and cond == "A":
            doc = self.git("show", f"{self.t['doc_rev']}:{self.t['doc_path']}")
            cmd += ["--append-system-prompt", f"This project's {self.t['doc_path']}:\n\n{doc}"]
        try:
            p = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, timeout=1800)
            out.write_text(p.stdout or json.dumps({"type": "result", "is_error": True, "error": p.stderr[-2000:]}))
        except subprocess.TimeoutExpired as e:
            text = e.stdout.decode() if isinstance(e.stdout, bytes) else (e.stdout or "")
            timeout = {"type": "result", "is_error": True, "subtype": "error_timeout", "duration_ms": 1800000}
            out.write_text(text.rstrip("\n") + "\n" + json.dumps(timeout))
        return name, "done" if self.finished(name) else "FAILED, run again"

    def jobs(self):
        for n in self.runs:
            for m in self.t["models"]:
                for f in self.t["fixes"]:
                    for c in CONDS:
                        name = f"{f['id']}-{m}-{c}-r{n}"
                        yield name, c, self.wt / name, f["prompt"] + FIX_SUFFIX, FIX_TOOLS, m
                for q in self.t["questions"]:
                    for c in CONDS:
                        yield f"{q['id']}-{m}-{c}-r{n}", c, self.wt / f"q-{c}", q["q"] + Q_SUFFIX, Q_TOOLS, m

    def run(self):
        self.out.mkdir(parents=True, exist_ok=True)
        with ThreadPoolExecutor(max_workers=12) as ex:
            for name, outcome in ex.map(self.run_one, list(self.jobs())):
                print(name, outcome, flush=True)

    def events(self, name):
        events = []
        for line in (self.out / f"{name}.jsonl").read_text().splitlines():
            try:
                events.append(json.loads(line))
            except json.JSONDecodeError:
                pass
        return events

    def result(self, events):
        return next((e for e in reversed(events) if e.get("type") == "result"), {})

    def transcript(self, name):
        events = self.events(name)
        result = self.result(events)
        doc_reads = tool_calls = 0
        models = set()
        for e in events:
            msg = e.get("message")
            if e.get("type") != "assistant" or not isinstance(msg, dict):
                continue
            models.add(msg.get("model"))
            for block in msg.get("content", []):
                if block.get("type") == "tool_use":
                    tool_calls += 1
                    doc_reads += Path(self.t["doc_path"]).name in json.dumps(block.get("input", {}))
        u = result.get("usage", {})
        return {"cost": round(result.get("total_cost_usd") or 0, 3), "turns": result.get("num_turns") or 0,
                "secs": round((result.get("duration_ms") or 0) / 1000), "out_tokens": u.get("output_tokens"),
                "tool_calls": tool_calls, "doc_reads": doc_reads, "subtype": result.get("subtype"),
                "resolved": sorted(filter(None, models)), "answer": result.get("result", "")}

    def stats(self, name):
        t = self.transcript(name)
        t.pop("answer")
        return t

    def hidden(self, path, f):
        for test in f["tests"]:
            (path / test).write_text(self.git("show", f"{f['fix']}:{test}"))
        modules = [t[:-3].replace("/", ".") for t in f["tests"]]
        p = subprocess.run(["uv", "run", "python", "-m", "unittest", *modules],
                           cwd=path, capture_output=True, text=True, timeout=900)
        text = p.stdout + p.stderr
        ran = re.search(r"Ran (\d+) test", text)
        bad = re.search(r"FAILED \(([^)]*)\)", text)
        fails = sum(int(n) for n in re.findall(r"(?:failures|errors)=(\d+)", bad.group(1))) if bad else 0
        return {"ran": int(ran.group(1)) if ran else 0, "fails": fails if ran else -1, "tail": text[-800:]}

    def sites(self, *rev, cwd=None):
        return set(self.git("diff", "--name-only", *rev, "--", *SITE_DIRS, cwd=cwd).split())

    def judge(self, name, prompt, labels, cwd, budget):
        out = self.out / f"{name}.json"
        if out.exists():
            text = out.read_text()
        else:
            cmd = ["claude", "-p", prompt, "--model", "opus", "--output-format", "json", "--permission-mode", "dontAsk",
                   "--allowedTools", Q_TOOLS, "--settings", self.settings, "--no-session-persistence",
                   "--max-budget-usd", budget]
            text = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, timeout=1800).stdout
        try:
            raw = json.loads(text)["result"]
            verdict = json.loads(raw[raw.index("{"):raw.rindex("}") + 1])
            missing = set(labels) - set(verdict)
        except (ValueError, KeyError) as exc:
            raise RuntimeError(f"{name}: no verdict in {text[:300]!r}") from exc
        if missing:
            raise RuntimeError(f"{name}: no verdict on {sorted(missing)}")
        out.write_text(text)
        return verdict

    def arms(self, seed):
        arms = [(m, c) for m in self.t["models"] for c in CONDS]
        random.Random(seed).shuffle(arms)
        return dict(zip(LABELS, arms))

    def score_fix(self, f):
        base = self.hidden(self.wt / f"{f['id']}-base", f)
        fix = self.hidden(self.wt / f"{f['id']}-fix", f)
        wanted = self.sites(f["base"], f["fix"])
        rows = []
        for n in self.runs:
            for m in self.t["models"]:
                for c in CONDS:
                    key = f"{f['id']}-{m}-{c}-r{n}"
                    path, patch = self.wt / key, self.out / f"{key}.diff"
                    if not patch.exists():
                        self.git("add", "-A", cwd=path)
                        patch.write_text(self.git("diff", "--cached", "HEAD", "--", ".",
                                                  f":(exclude){self.t['doc_path']}", cwd=path))
                    touched = self.sites("--cached", "HEAD", cwd=path)
                    changed = sum(1 for x in patch.read_text().splitlines()
                                  if x[:1] in "+-" and x[:3] not in ("+++", "---"))
                    tests = self.hidden(path, f)
                    if not tests["ran"]:
                        tests["fails"] = fix["ran"]
                    rows.append({"kind": "fix", "id": f["id"], "model": m, "cond": c, "run": n, **tests,
                                 **self.stats(key), "diff_lines": changed,
                                 "site_recall": len(touched & wanted) / len(wanted) if wanted else None,
                                 "missed_sites": sorted(wanted - touched)})
            if f.get("places"):
                verdicts = self.review_fix(f, n)
                for row in rows:
                    if row["run"] == n:
                        row.update(verdicts[row["model"], row["cond"]])
        return {"id": f["id"], "base": base, "fix": fix}, rows

    def review_fix(self, f, n):
        arms = self.arms(f"{f['id']}-{n}")
        reference = self.git("diff", f["base"], f["fix"], "--", *SITE_DIRS, "tests")
        diffs = "\n\n".join(f"Change {label}:\n" + (self.out / f"{f['id']}-{m}-{c}-r{n}.diff").read_text()
                            for label, (m, c) in arms.items())
        keys = ", ".join(f'"{label}": {{"missed": [n, ...], "broken": ["..."]}}' for label in arms)
        places = "\n".join(f"{i}. {place}" for i, place in enumerate(f["places"], 1))
        prompt = REVIEW.format(n=len(arms), task=f["prompt"], places=places, reference=reference, diffs=diffs, keys=keys)
        verdict = self.judge(f"review-{f['id']}-r{n}", prompt, arms, self.wt / f"{f['id']}-base", "6")
        res = {}
        for label, arm in arms.items():
            missed = sorted(set(verdict[label]["missed"]) & set(range(1, len(f["places"]) + 1)))
            res[arm] = {"places": 1 - len(missed) / len(f["places"]), "missed_places": missed,
                        "broken": verdict[label]["broken"]}
        return res

    def grade_q(self, job):
        q, n = job
        arms = self.arms(f"{q['id']}-{n}")
        answers = "\n\n".join(f"Answer {label}:\n" + self.transcript(f"{q['id']}-{m}-{c}-r{n}")["answer"]
                              for label, (m, c) in arms.items())
        keys = ", ".join(f'"{label}": {{"score": n, "wrong": ["..."]}}' for label in arms)
        prompt = GRADE.format(n=len(arms), q=q["q"], answers=answers, keys=keys)
        verdict = self.judge(f"grade-{q['id']}-r{n}", prompt, arms, self.wt / "q-B", "4")
        return [{"kind": "question", "id": q["id"], "covered": q["covered"], "model": m, "cond": c, "run": n,
                 **verdict[label], **self.stats(f"{q['id']}-{m}-{c}-r{n}")} for label, (m, c) in arms.items()]

    def score(self):
        unfinished = [job[0] for job in self.jobs() if not self.finished(job[0])]
        if unfinished:
            sys.exit(f"{len(unfinished)} runs have no result, run again: {' '.join(unfinished)}")
        with ThreadPoolExecutor(max_workers=6) as ex:
            fixes = list(ex.map(self.score_fix, self.t["fixes"]))
            graded = list(ex.map(self.grade_q, [(q, n) for n in self.runs for q in self.t["questions"]]))
        rows = [row for _, fix_rows in fixes for row in fix_rows] + [row for rows in graded for row in rows]
        scores = {"checks": [check for check, _ in fixes], "rows": rows}
        (self.out / "scores.json").write_text(json.dumps(scores, indent=1))

    def report(self):
        scores = json.loads((self.out / "scores.json").read_text())
        rows, models = scores["rows"], self.t["models"]
        runs = sorted({r["run"] for r in rows})
        for kind, metrics in METRICS.items():
            of_kind = [r for r in rows if r["kind"] == kind]
            if not of_kind:
                continue
            metrics = [x for x in metrics if all(number(r, x[1]) is not None for r in of_kind)]
            ids = list(dict.fromkeys(r["id"] for r in of_kind))
            print(f"## {TITLES[kind]}: {len(ids)} tasks, {len(runs)} runs each\n")
            print("Mean per task, with the lowest and highest run.\n")
            body = []
            for m in models:
                for c in CONDS:
                    arm = [r for r in of_kind if (r["model"], r["cond"]) == (m, c)]
                    cells = []
                    for _, field, _ in metrics:
                        by_run = [mean(number(r, field) for r in arm if r["run"] == n) for n in runs]
                        cells.append(f"{mean(by_run):.2f} ({min(by_run):.2f}-{max(by_run):.2f})")
                    body.append([f"{m}-{c}", *cells, sum(bool(r["doc_reads"]) for r in arm)])
            table(["arm", *[x[0] for x in metrics], "runs naming the doc in a tool call"], body)
            print("With the doc minus without it. The interval resamples tasks, then runs within each. "
                  "The last column counts task and model pairs, averaged over runs.\n")
            body = []
            for title, field, sign in metrics:
                for name, chosen in [("all", models), *[(m, [m]) for m in models]]:
                    cells = [{m: {c: [number(r, field) for r in of_kind if (r["id"], r["model"], r["cond"]) == (i, m, c)]
                                  for c in CONDS} for m in chosen} for i in ids]
                    low, high = interval(cells)
                    gains = [round(sign * (mean(arms["A"]) - mean(arms["B"])), 9) for t in cells for arms in t.values()]
                    body.append([title, name, f"{difference(cells):+.3f}", f"{low:+.3f} to {high:+.3f}",
                                 f"{sum(g > 0 for g in gains)} / {sum(g == 0 for g in gains)} / {sum(g < 0 for g in gains)}"])
            table(["metric", "model", "A - B", "95% interval", "doc better / same / worse"], body)
            arms = [(m, c) for m in models for c in CONDS]
            body = []
            for i in ids:
                for title, field, _ in metrics[:3 if kind == "fix" else 2]:
                    cells = [", ".join(f"{number(r, field):.2f}".rstrip("0").rstrip(".") for r in of_kind
                                       if (r["id"], r["model"], r["cond"]) == (i, m, c)) for m, c in arms]
                    body.append([i, title, *cells])
            table(["task", "metric", *[f"{m}-{c}" for m, c in arms]], body)
        for check in scores["checks"]:
            print(f"{check['id']}: PR tests fail {check['base']['fails']} at the base, {check['fix']['fails']} at the fix")
        judges = [json.loads(p.read_text()).get("total_cost_usd", 0)
                  for stem in ("review", "grade") for p in self.out.glob(f"{stem}-*-r*.json")]
        print(f"\nAgents cost ${sum(r['cost'] for r in rows):.2f} and graders ${sum(judges):.2f}. "
              f"Models: {', '.join(sorted({x for r in rows for x in r['resolved']}))}.")

    def cleanup(self):
        shutil.rmtree(self.wt)


def main():
    here = Path(__file__).resolve().parent
    ap = argparse.ArgumentParser()
    ap.add_argument("tasks")
    ap.add_argument("step", choices=["setup", "run", "score", "report", "cleanup"])
    ap.add_argument("--src", default=str(here.parent.parent))
    ap.add_argument("--out")
    ap.add_argument("--inject-doc", action="store_true")
    ap.add_argument("--runs", type=int, default=3)
    a = ap.parse_args()
    stem = Path(a.tasks).stem + ("-inject" if a.inject_doc else "")
    out = Path(a.out) if a.out else Path.home() / ".cache" / "docs-eval" / stem
    out.mkdir(mode=0o700, parents=True, exist_ok=True)
    if out.stat().st_uid != os.getuid():
        sys.exit(f"{out} belongs to another user")
    getattr(Eval(a.tasks, a.src, out, a.inject_doc, a.runs), a.step)()


if __name__ == "__main__":
    main()
