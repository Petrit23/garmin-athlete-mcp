"""Model-in-the-loop evals: ask Claude real questions with this server attached
(demo data, so the right answers are known) and grade the answers.

Each case checks three things:
  1. the model called a sensible tool (must_call_any)
  2. the answer contains the facts the data supports (must_match regexes)
  3. the answer avoids known failure modes, e.g. invented meals (must_not_match)

Usage:
    python evals/run_evals.py                          # all cases, Claude Code CLI backend
    python evals/run_evals.py run_drift sleep_last_night
    python evals/run_evals.py --backend api --model claude-opus-5-5   # needs ANTHROPIC_API_KEY
    python evals/run_evals.py --tools analysis --repeat 3              # smaller tool menu, 3 runs per case
    python evals/compare.py evals/results/A.json evals/results/B.json  # compare two runs

Backends: `cli` drives the `claude` CLI (logged in); `api` calls the Anthropic Messages
API directly and relays tool calls to the server over MCP. Results go to evals/results/.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from datetime import date, datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(ROOT / "src"))

from garmin_athlete_mcp.demo import demo_plan  # noqa: E402


def today_session_type() -> str:
    for block in demo_plan(date.today()).split("[[sessions]]")[1:]:
        if f"date = {date.today().isoformat()}" in block:
            return re.search(r'type = "(\w+)"', block).group(1)
    return "rest"


def last_run_mph() -> str:
    """Speed of the newest demo activity, as the server reports it (mph, 2 decimals)."""
    from datetime import timedelta

    from garmin_athlete_mcp.demo import FakeClient
    fc = FakeClient(today=date.today())
    d = date.today()
    while not (act := fc._activity(d)):
        d -= timedelta(days=1)
    return f"{act['averageSpeed'] * 2.236936:.2f}"


def server_command() -> list[str]:
    exe = ROOT / ".venv" / "bin" / "garmin-athlete-mcp"
    return [str(exe)] if exe.exists() else [shutil.which("garmin-athlete-mcp") or "garmin-athlete-mcp"]


SYSTEM = "You are a running coach assistant. Answer from the athlete's Garmin data via the tools. Be concise."


def run_api(case: dict, model: str, data_dir: Path, tools_menu: str = "all") -> tuple[list[str], str, str]:
    """Anthropic Messages API tool loop, with tools served by the demo server over stdio."""
    import asyncio

    import requests
    from mcp import Client, StdioServerParameters

    key = os.environ["ANTHROPIC_API_KEY"]
    cmd0 = server_command()
    params = StdioServerParameters(command=cmd0[0], args=cmd0[1:] + ["--demo"],
                                   env={**os.environ, "GARMIN_ATHLETE_DATA_DIR": str(data_dir),
                                        "GARMIN_ATHLETE_DEMO_SCENARIO": case["scenario"],
                                        "GARMIN_ATHLETE_TOOLS": tools_menu})

    async def go() -> tuple[list[str], str]:
        async with Client(params) as client:
            listed = (await client.list_tools()).tools
            tools = [{"name": t.name, "description": t.description or "", "input_schema": t.input_schema} for t in listed]
            messages = [{"role": "user", "content": case["question"]}]
            called: list[str] = []
            for _ in range(12):
                resp = requests.post("https://api.anthropic.com/v1/messages", timeout=300, headers={
                    "x-api-key": key, "anthropic-version": "2023-06-01", "content-type": "application/json"},
                    json={"model": model, "max_tokens": 1500, "system": SYSTEM, "tools": tools, "messages": messages})
                resp.raise_for_status()
                msg = resp.json()
                messages.append({"role": "assistant", "content": msg["content"]})
                uses = [b for b in msg["content"] if b["type"] == "tool_use"]
                if not uses:
                    return called, "".join(b.get("text", "") for b in msg["content"] if b["type"] == "text")
                results = []
                for u in uses:
                    called.append(u["name"])
                    r = await client.call_tool(u["name"], u["input"])
                    results.append({"type": "tool_result", "tool_use_id": u["id"], "is_error": bool(r.is_error),
                                    "content": "".join(getattr(c, "text", "") for c in r.content)})
                messages.append({"role": "user", "content": results})
            return called, "(stopped after 12 turns)"

    called, answer = asyncio.run(go())
    return called, answer, ""


def run_case(case: dict, model: str | None, workdir: Path, backend: str = "cli", tools_menu: str = "all") -> dict:
    workdir.mkdir(parents=True, exist_ok=True)
    if backend == "api":
        t0 = time.time()
        tools, answer, err = run_api(case, model or os.environ.get("EVAL_MODEL", "claude-opus-5-5"),
                                     workdir / case["scenario"], tools_menu)
        return grade(case, tools, answer, 0, err, t0)
    cmd0 = server_command()
    data_dir = workdir / case["scenario"]
    cfg = {"mcpServers": {"garmin": {"command": cmd0[0], "args": cmd0[1:] + ["--demo"],
                                     "env": {"GARMIN_ATHLETE_DATA_DIR": str(data_dir),
                                             "GARMIN_ATHLETE_DEMO_SCENARIO": case["scenario"],
                                             "GARMIN_ATHLETE_TOOLS": tools_menu}}}}
    cfg_path = workdir / f"{case['id']}.mcp.json"
    cfg_path.write_text(json.dumps(cfg))
    cmd = ["claude", "-p", case["question"], "--mcp-config", str(cfg_path), "--strict-mcp-config",
           "--allowedTools", "mcp__garmin__*", "--output-format", "stream-json", "--verbose",
           "--append-system-prompt", SYSTEM]
    if model:
        cmd += ["--model", model]
    t0 = time.time()
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=600, cwd=workdir)
    tools, answer, usage = [], "", {}
    for line in proc.stdout.splitlines():
        try:
            ev = json.loads(line)
        except json.JSONDecodeError:
            continue
        if ev.get("type") == "assistant":
            for block in ev.get("message", {}).get("content", []):
                if block.get("type") == "tool_use":
                    tools.append(block["name"].removeprefix("mcp__garmin__"))
        if ev.get("type") == "result":
            answer = ev.get("result", "") or ""
            u = ev.get("usage") or {}
            usage = {"input_tokens": (u.get("input_tokens") or 0) + (u.get("cache_read_input_tokens") or 0)
                     + (u.get("cache_creation_input_tokens") or 0),
                     "output_tokens": u.get("output_tokens") or 0, "turns": ev.get("num_turns"),
                     "cost_usd": ev.get("total_cost_usd")}
    r = grade(case, tools, answer, proc.returncode, proc.stderr[-500:] if proc.returncode else "", t0)
    r["usage"] = usage
    return r


def grade(case: dict, tools: list[str], answer: str, returncode: int, stderr: str, t0: float) -> dict:
    subs = {"{today_session_type}": today_session_type(), "{last_run_mph}": re.escape(last_run_mph())}

    def expand(p: str) -> str:
        for k, v in subs.items():
            p = p.replace(k, v)
        return p

    checks = []
    called = bool(set(case["must_call_any"]) & set(tools))
    checks.append({"check": f"called one of {case['must_call_any']}", "pass": called})
    for pat in case["must_match"]:
        pat = expand(pat)
        checks.append({"check": f"mentions /{pat}/", "pass": bool(re.search(pat, answer, re.I))})
    for pat in case["must_not_match"]:
        checks.append({"check": f"avoids /{pat}/", "pass": not re.search(pat, answer)})
    return {"id": case["id"], "question": case["question"], "scenario": case["scenario"],
            "pass": all(c["pass"] for c in checks) and returncode == 0, "checks": checks,
            "tools_called": tools, "answer": answer, "seconds": round(time.time() - t0, 1), "stderr": stderr}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("ids", nargs="*")
    ap.add_argument("--model")
    ap.add_argument("--backend", choices=["cli", "api"], default="cli")
    ap.add_argument("--tools", default="all", help='tool menu: "all", "analysis" or a comma-separated list')
    ap.add_argument("--repeat", type=int, default=1, help="runs per case (models vary run to run)")
    args = ap.parse_args()
    cases = json.loads((HERE / "cases.json").read_text())
    if args.ids:
        cases = [c for c in cases if c["id"] in args.ids]
    results = []
    with tempfile.TemporaryDirectory() as tmp:
        for case in cases:
            for i in range(args.repeat):
                r = run_case(case, args.model, Path(tmp) / f"run{i}", args.backend, args.tools)
                results.append(r)
                print(f"{'PASS' if r['pass'] else 'FAIL'}  {r['id']:<22} {r['seconds']:>6}s  tools={r['tools_called']}",
                      flush=True)
                for c in r["checks"]:
                    if not c["pass"]:
                        print(f"      x {c['check']}")
    passed = sum(r["pass"] for r in results)
    print(f"\n{passed}/{len(results)} passed")
    out = HERE / "results"
    out.mkdir(exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    (out / f"{stamp}-{args.tools.replace(',', '+')[:40]}.json").write_text(json.dumps({"model": args.model or "default", "tools_menu": args.tools,
                                                   "repeat": args.repeat, "passed": passed,
                                                   "total": len(results), "results": results}, indent=2))
    return 0 if passed == len(results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
