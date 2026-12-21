import argparse
import json
import os
import random
import re
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

CONDS = "AB"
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
    "the reference change, which is the current directory. Judge each change as a pull request for the task: does it "
    "change every place the task needs (each front end, the docs and specs that describe the behaviour), and does it "
    "keep the rules the rest of the code relies on? The reference diff is how the maintainers did it; another design "
    "that meets the task is as good. Grade each change on its own; do not rank them against each other.\n\n"
    "Task:\n{task}\n\nReference diff:\n{reference}\n\n{diffs}\n\n"
    "For each change give a score of 0 (does not do the task), 1 (does part of it, or breaks something) or 2 "
    "(does the task completely), list the places it should have changed and did not, and what it breaks. "
    "Reply with only JSON:\n{{{keys}}}"
)
SITE_DIRS = ("vncdotool", "docs", "specs")


class Eval:
    def __init__(self, tasks, src, out, inject=False):
        self.t = json.loads(Path(tasks).read_text())
        self.src = Path(src).resolve()
        self.inject = inject
        self.wt = Path(out) / "wt"
        self.out = Path(out) / "results"

    def git(self, *args, cwd=None):
        return subprocess.run(["git", "-C", str(cwd or self.src), *args], check=True, capture_output=True, text=True).stdout

    def make(self, name, rev, cond):
        path = self.wt / f"{name}-{cond}"
        if path.exists():
            return
        self.git("worktree", "add", "--detach", str(path), rev)
        if cond not in CONDS:
            return
        doc, claude = path / self.t["doc_path"], path / "CLAUDE.md"
        text = claude.read_text() if claude.exists() else ""
        if cond == "A" and not doc.exists():
            doc.parent.mkdir(parents=True, exist_ok=True)
            doc.write_text(self.git("show", f"{self.t['doc_rev']}:{self.t['doc_path']}"))
            if self.t["pointer_marker"] not in text:
                claude.write_text(text + self.t["pointer"])
        if cond == "B" and doc.exists():
            doc.unlink()
            assert self.t["pointer_block"] in text
            claude.write_text(text.replace(self.t["pointer_block"], ""))
        self.git("add", "-A", cwd=path)
        if self.git("status", "--porcelain", cwd=path).strip():
            self.git("-c", "core.hooksPath=/dev/null", "commit", "-q", "-m", "Project docs", cwd=path)

    def setup(self):
        self.wt.mkdir(parents=True, exist_ok=True)
        for f in self.t["fixes"]:
            for m in self.t["models"]:
                for c in CONDS:
                    self.make(f"{f['id']}-{m}", f["base"], c)
            self.make(f["id"], f["base"], "base")
            self.make(f["id"], f["fix"], "fix")
        for c in CONDS:
            self.make("q", self.t["question_rev"], c)

    def run_one(self, job):
        name, cwd, prompt, tools, model = job
        out = self.out / f"{name}.jsonl"
        if out.exists():
            return name, "cached"
        cmd = ["claude", "-p", prompt, "--model", model, "--output-format", "stream-json", "--verbose",
               "--permission-mode", "dontAsk", "--allowedTools", tools, "--no-session-persistence", "--max-budget-usd", "4"]
        if self.inject and name.endswith("-A"):
            doc = self.git("show", f"{self.t['doc_rev']}:{self.t['doc_path']}")
            cmd += ["--append-system-prompt", f"This project's {self.t['doc_path']}:\n\n{doc}"]
        try:
            p = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, timeout=1800)
            out.write_text(p.stdout or json.dumps({"type": "result", "error": p.stderr[-2000:]}))
            return name, p.returncode
        except subprocess.TimeoutExpired as e:
            out.write_text(e.stdout.decode() if isinstance(e.stdout, bytes) else (e.stdout or ""))
            return name, "timeout"

    def jobs(self):
        for m in self.t["models"]:
            for f in self.t["fixes"]:
                for c in CONDS:
                    yield f"{f['id']}-{m}-{c}", self.wt / f"{f['id']}-{m}-{c}", f["prompt"] + FIX_SUFFIX, FIX_TOOLS, m
            for q in self.t["questions"]:
                for c in CONDS:
                    yield f"{q['id']}-{m}-{c}", self.wt / f"q-{c}", q["q"] + Q_SUFFIX, Q_TOOLS, m

    def run(self):
        self.out.mkdir(parents=True, exist_ok=True)
        with ThreadPoolExecutor(max_workers=12) as ex:
            for name, rc in ex.map(self.run_one, list(self.jobs())):
                print(name, rc, flush=True)

    def transcript(self, name):
        events = []
        for line in (self.out / f"{name}.jsonl").read_text().splitlines():
            try:
                events.append(json.loads(line))
            except json.JSONDecodeError:
                pass
        result = next((e for e in reversed(events) if e.get("type") == "result"), {})
        doc_reads = tool_calls = 0
        for e in events:
            msg = e.get("message")
            if e.get("type") != "assistant" or not isinstance(msg, dict):
                continue
            for block in msg.get("content", []):
                if block.get("type") == "tool_use":
                    tool_calls += 1
                    doc_reads += Path(self.t["doc_path"]).name in json.dumps(block.get("input", {}))
        u = result.get("usage", {})
        return {"cost": round(result.get("total_cost_usd") or 0, 3), "turns": result.get("num_turns") or 0,
                "secs": round((result.get("duration_ms") or 0) / 1000), "out_tokens": u.get("output_tokens"),
                "tool_calls": tool_calls, "doc_reads": doc_reads, "subtype": result.get("subtype"),
                "answer": result.get("result", "")}

    def stats(self, name):
        t = self.transcript(name)
        t.pop("answer")
        return t

    def hidden(self, path, f):
        subprocess.run(["git", "checkout", f["fix"], "--", *f["tests"]], cwd=path, capture_output=True)
        modules = [t[:-3].replace("/", ".") for t in f["tests"]]
        p = subprocess.run(["uv", "run", "python", "-m", "unittest", *modules],
                           cwd=path, capture_output=True, text=True, timeout=900)
        text = p.stdout + p.stderr
        ran = re.search(r"Ran (\d+) test", text)
        bad = re.search(r"FAILED \(([^)]*)\)", text)
        fails = sum(int(n) for n in re.findall(r"(?:failures|errors)=(\d+)", bad.group(1))) if bad else 0
        return {"ran": int(ran.group(1)) if ran else 0, "fails": fails if ran else -1, "tail": text[-800:]}

    def sites(self, *rev, cwd=None):
        names = self.git("diff", "--name-only", *rev, "--", *SITE_DIRS, cwd=cwd).split()
        return {n for n in names if not n.startswith("tests/")}

    def score_fix(self, f):
        res = {"id": f["id"],
               "base": self.hidden(self.wt / f"{f['id']}-base", f),
               "fix": self.hidden(self.wt / f"{f['id']}-fix", f)}
        wanted = self.sites(f["base"], f["fix"])
        for m in self.t["models"]:
            for c in CONDS:
                key = f"{f['id']}-{m}-{c}"
                path = self.wt / key
                self.git("add", "-A", cwd=path)
                diff = self.git("diff", "--cached", "HEAD", cwd=path)
                (self.out / f"{key}.diff").write_text(diff)
                touched = self.sites("--cached", "HEAD", cwd=path)
                changed = sum(1 for x in diff.splitlines() if x[:1] in "+-" and x[:3] not in ("+++", "---"))
                res[f"{m}-{c}"] = {**self.hidden(path, f), **self.stats(key), "diff_lines": changed,
                                   "site_recall": round(len(touched & wanted) / len(wanted), 2) if wanted else None,
                                   "missed_sites": sorted(wanted - touched)}
        if f.get("review"):
            res.update(self.review_fix(f))
        return res

    def review_fix(self, f):
        arms = [(m, c) for m in self.t["models"] for c in CONDS]
        labels = "STUVWXYZ"
        random.Random(f["id"]).shuffle(arms)
        out = self.out / f"review-{f['id']}.json"
        if not out.exists():
            reference = self.git("diff", f["base"], f["fix"], "--", *SITE_DIRS, "tests")
            diffs = "\n\n".join(f"Change {labels[i]}:\n" + (self.out / f"{f['id']}-{m}-{c}.diff").read_text()
                                for i, (m, c) in enumerate(arms))
            keys = ", ".join(f'"{labels[i]}": {{"score": n, "missed": ["..."], "broken": ["..."]}}' for i in range(len(arms)))
            prompt = REVIEW.format(n=len(arms), task=f["prompt"], reference=reference, diffs=diffs, keys=keys)
            cmd = ["claude", "-p", prompt, "--model", "opus", "--output-format", "json", "--permission-mode", "dontAsk",
                   "--allowedTools", Q_TOOLS, "--no-session-persistence", "--max-budget-usd", "6"]
            p = subprocess.run(cmd, cwd=self.wt / f"{f['id']}-base", capture_output=True, text=True, timeout=1800)
            out.write_text(p.stdout)
        raw = json.loads(out.read_text()).get("result", "")
        g = json.loads(raw[raw.index("{"):raw.rindex("}") + 1])
        return {f"review-{m}-{c}": g[labels[i]] for i, (m, c) in enumerate(arms)}

    def grade_q(self, q):
        arms = [(m, c) for m in self.t["models"] for c in CONDS]
        labels = "STUVWXYZ"
        random.Random(q["id"]).shuffle(arms)
        out = self.out / f"grade-{q['id']}.json"
        if not out.exists():
            answers = "\n\n".join(f"Answer {labels[i]}:\n" + self.transcript(f"{q['id']}-{m}-{c}")["answer"]
                                  for i, (m, c) in enumerate(arms))
            keys = ", ".join(f'"{labels[i]}": {{"score": n, "wrong": ["..."]}}' for i in range(len(arms)))
            prompt = GRADE.format(n=len(arms), q=q["q"], answers=answers, keys=keys)
            cmd = ["claude", "-p", prompt, "--model", "opus", "--output-format", "json", "--permission-mode", "dontAsk",
                   "--allowedTools", Q_TOOLS, "--no-session-persistence", "--max-budget-usd", "4"]
            p = subprocess.run(cmd, cwd=self.wt / "q-B", capture_output=True, text=True, timeout=1800)
            out.write_text(p.stdout)
        raw = json.loads(out.read_text()).get("result", "")
        g = json.loads(raw[raw.index("{"):raw.rindex("}") + 1])
        res = {"id": q["id"], "covered": q["covered"], "reference": g.get("reference")}
        for i, (m, c) in enumerate(arms):
            res[f"{m}-{c}"] = {**g[labels[i]], **self.stats(f"{q['id']}-{m}-{c}")}
        return res

    def score(self):
        with ThreadPoolExecutor(max_workers=6) as ex:
            fixes = list(ex.map(self.score_fix, self.t["fixes"]))
            (self.out / "fixes-score.json").write_text(json.dumps(fixes, indent=1))
            qs = list(ex.map(self.grade_q, self.t["questions"]))
            (self.out / "questions-score.json").write_text(json.dumps(qs, indent=1))

    def report(self):
        fixes = json.loads((self.out / "fixes-score.json").read_text())
        qs = json.loads((self.out / "questions-score.json").read_text())
        arms = [f"{m}-{c}" for m in self.t["models"] for c in CONDS]
        print("| arm | fixes passing | hidden fails | review score | site recall | fix cost | fix turns "
              "| fix runs reading doc | covered score | uncovered score | wrong claims | question cost "
              "| question runs reading doc |")
        print("|" + "---|" * 13)
        for k in arms:
            fa, qa = [f[k] for f in fixes], [q[k] for q in qs]
            reviews = [f[f"review-{k}"]["score"] for f in fixes if f"review-{k}" in f]
            recalls = [a["site_recall"] for a in fa if a.get("site_recall") is not None]
            row = [k, sum(a["fails"] == 0 for a in fa), sum(max(a["fails"], 0) for a in fa),
                   sum(reviews) if reviews else "-", round(sum(recalls) / len(recalls), 2) if recalls else "-",
                   round(sum(a["cost"] for a in fa), 2), sum(a["turns"] for a in fa),
                   sum(bool(a["doc_reads"]) for a in fa),
                   sum(q[k]["score"] for q in qs if q["covered"]),
                   sum(q[k]["score"] for q in qs if not q["covered"]),
                   sum(len(a["wrong"]) for a in qa), round(sum(a["cost"] for a in qa), 2),
                   sum(bool(a["doc_reads"]) for a in qa)]
            print("| " + " | ".join(str(x) for x in row) + " |")
        print("\n| task | base | fix | " + " | ".join(arms) + " |")
        print("|" + "---|" * (3 + len(arms)))
        for f in fixes:
            cells = [f["id"], f["base"]["fails"], f["fix"]["fails"],
                     *[f"{f[k]['fails']} / {f.get(f'review-{k}', {}).get('score', '-')} / {f[k].get('site_recall')}"
                       for k in arms]]
            print("| " + " | ".join(str(x) for x in cells) + " |")
        for q in qs:
            kind = "covered" if q["covered"] else "uncovered"
            print(f"| {q['id']} | {kind} | | " + " | ".join(str(q[k]["score"]) for k in arms) + " |")

    def cleanup(self):
        for d in self.wt.iterdir():
            subprocess.run(["git", "-C", str(d), "worktree", "remove", "--force", str(d)], capture_output=True)


def main():
    here = Path(__file__).resolve().parent
    ap = argparse.ArgumentParser()
    ap.add_argument("tasks")
    ap.add_argument("step", choices=["setup", "run", "score", "report", "cleanup"])
    ap.add_argument("--src", default=str(here.parent.parent))
    ap.add_argument("--out")
    ap.add_argument("--inject-doc", action="store_true")
    a = ap.parse_args()
    stem = Path(a.tasks).stem + ("-inject" if a.inject_doc else "")
    out = Path(a.out) if a.out else Path.home() / ".cache" / "docs-eval" / stem
    out.mkdir(mode=0o700, parents=True, exist_ok=True)
    if out.stat().st_uid != os.getuid():
        sys.exit(f"{out} belongs to another user")
    getattr(Eval(a.tasks, a.src, out, a.inject_doc), a.step)()


if __name__ == "__main__":
    main()
