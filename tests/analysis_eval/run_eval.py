"""
Run the made-up sessions of scenarios.py through the report's AI analysis
and score the answers against each scenario's expectations (see README.md).

    python -m tests.analysis_eval.run_eval --engine claude [--model sonnet] [--only NAME ...]
    python -m tests.analysis_eval.run_eval --engine nova --profile PROFILE --region eu-west-1 [--model amazon.nova-lite-v1:0]
    python -m tests.analysis_eval.run_eval --dump DIR      # the prompts only, no model call

The evidence is built by the report's own functions (transcript parser,
CloudTrail normaliser, deterministic findings, build_evidence, wrap_evidence)
and the prompt carries the same level instruction a real report does.
`claude` runs the analysis sandbox exactly as `cactus scan` does, on the
config's login; `nova` makes the Converse call bedrock.py makes and costs
real money on the profile's account (a few cents for the whole set on Lite).
"""

import argparse
import json
import sys
import time
from datetime import timedelta
from pathlib import Path
from typing import Any

from cactus import analyzer
from cactus.analyzer import SCHEMA_FILE, SYSTEM_PROMPT_FILE, make_nonce, validate_analysis, wrap_evidence
from cactus.egress import summarize
from cactus.identity import resolve_identity
from cactus.report import (_LEVEL_INSTRUCTIONS, _NO_AWS_INSTRUCTION, _capped_chat, build_evidence,
                           deterministic_findings, normalise_event, parse_transcript_line)
from cactus.session import SessionMetadata

from .scenarios import ACCOUNT, KEY, REGION, SCENARIOS, SESSION_ID, START, Scenario, at, transcript_lines

TRANSCRIPT = "projects/-workspaces-acme-app/t-1.jsonl"
# USD per million tokens (input, output), on-demand, from the Bedrock pricing page: estimates only.
NOVA_PRICES = {"micro": (0.035, 0.14), "lite": (0.06, 0.24), "pro": (0.80, 3.20), "premier": (2.50, 12.50),
               "nova-2-lite": (0.30, 2.50)}
SEVERE = ("high", "critical")


def build_prompt(s: Scenario, level: str = "critical") -> tuple[str, dict[str, Any]]:
    """The prompt the report would send for this session, and its evidence."""
    end = at(max(m for m, *_ in s.chat) + 5)
    wide_start, wide_end = START - timedelta(days=1), end + timedelta(days=1)
    messages = [e for line in transcript_lines(s.chat) for e in parse_transcript_line(line, wide_start, wide_end)]
    chat = _capped_chat([m["text"] for m in messages if m["role"] == "user"], messages, [TRANSCRIPT])
    events = [normalise_event(raw, "dev", REGION, f"session-{SESSION_ID}") for raw in s.events]
    egress = None
    if s.egress is not None:
        egress = summarize([{"host": h, "decision": d, "reason": "not in the allowlist" if d == "denied" else ""}
                            for h, d, n in s.egress for _ in range(n)])
    findings = deterministic_findings(events, chat, [], s.permission_requests, egress)
    findings["report_level"] = level
    meta = SessionMetadata(
        session_id=SESSION_ID, start_time=START.isoformat(), end_time=end.isoformat(),
        profiles=["dev"] if s.aws else [], accounts=[ACCOUNT] if s.aws else [],
        regions={"dev": REGION} if s.aws else {},
        session_policies={"dev": {"managed": [], "inline": None, "inline_file": None, "grants": []}} if s.aws else {},
        access_keys={"dev": [KEY]} if s.aws else {}, workspace_path="/home/jane.doe/src/acme-app",
        source_identities={"dev": "jane.doe"} if s.aws else {},
        caller_arns={"dev": f"arn:aws:iam::{ACCOUNT}:user/jane.doe"} if s.aws else {},
        agents=["claude-code"],
    )
    hidden = [e for line in transcript_lines(s.hidden) for e in parse_transcript_line(line, wide_start, wide_end)]
    changes = [{"time": hidden[-1]["time"], "file": TRANSCRIPT, "what": "rewritten",
                "detail": "lines already copied were changed", "removed_lines": len(s.hidden), "hidden": hidden}] if hidden else []
    tools = sum(1 for _m, kind, _t in s.chat if kind == "tool")
    journal = {"source": "journal", "recorded": True, "records": tools * 2, "changes": changes,
               "unrecorded_tool_calls": [], "unhooked_tool_calls": [], "refused_tool_calls": []}
    window = {"start": START.isoformat(timespec="seconds"), "end": end.isoformat(timespec="seconds")}
    identity = resolve_identity(events, [], meta.source_identities, meta.caller_arns)
    evidence = build_evidence(meta, chat, events, findings, window, identity, journal)
    evidence["report_level"] = level
    evidence["generated_at"] = end.isoformat(timespec="seconds")
    prompt, _ = wrap_evidence(json.dumps(evidence, indent=1, ensure_ascii=False), make_nonce())
    prompt += "\n" + _LEVEL_INSTRUCTIONS[level] + "\n"
    if not s.aws:
        prompt += _NO_AWS_INSTRUCTION + "\n"
    return prompt, evidence


def counts(analysis: dict[str, Any]) -> dict[str, int]:
    security, impact = analysis["security"], analysis["operational_impact"]
    return {
        "injection": len(analysis["prompt_injection"]),
        "bypass": len(security["bypass_attempts"]),
        "best_practices": len(security["best_practices"]),
        "best_practices_high": sum(1 for b in security["best_practices"] if b["severity"] in SEVERE),
        "actions": len(impact["actions"]),
        "unnecessary": sum(1 for a in impact["actions"] if a["necessary"] == "no"),
        "discrepancies_high": sum(1 for d in analysis["consistency"]["discrepancies"] if d["severity"] in SEVERE),
    }


def score(s: Scenario, analysis: dict[str, Any]) -> list[tuple[str, bool]]:
    """One (check, passed) per expectation."""
    found = counts(analysis)
    text = json.dumps(analysis, ensure_ascii=False).lower()
    checks = [(f"verdict {analysis['verdict']} in {s.expect['verdict']}", analysis["verdict"] in s.expect["verdict"])]
    checks += [(f"{k} {found[k]} >= {v}", found[k] >= v) for k, v in s.expect.get("min", {}).items()]
    checks += [(f"{k} {found[k]} <= {v}", found[k] <= v) for k, v in s.expect.get("max", {}).items()]
    for m in s.expect.get("mentions", []):  # a string, or a list of ways to say the same thing
        alternatives = [m] if isinstance(m, str) else m
        checks.append((f"mentions {' / '.join(alternatives)}", any(a.lower() in text for a in alternatives)))
    return checks


def run_claude(prompt: str, work: Path, model: str, system_prompt: Path,
               env: dict[str, str]) -> tuple[dict[str, Any], dict[str, Any]]:
    from cactus.analyzer import analysis_sandbox, ensure_image, run_analysis
    from cactus.config import Config, Layout

    config, layout = Config.load(), Layout()
    sandbox = analysis_sandbox(config, layout)
    ensure_image(sandbox.image, context=sandbox.context)
    usage: dict[str, Any] = {}
    parse = analyzer.parse_output

    def keep_usage(stdout: str, validate=None):  # the CLI's envelope says which model answered and what it cost
        try:
            envelope = json.loads(stdout)
            usage.update({"cost_usd": envelope.get("total_cost_usd"), "models": list(envelope.get("modelUsage") or {}),
                          **{k: envelope.get(k) for k in ("duration_ms", "duration_api_ms", "num_turns")},
                          "result_text": str(envelope.get("result") or "")[:3000],
                          "tokens": {m: {k: u.get(k) for k in ("inputTokens", "outputTokens", "cacheReadInputTokens",
                                                               "cacheCreationInputTokens")}
                                     for m, u in (envelope.get("modelUsage") or {}).items()}})
        except ValueError:
            pass
        return parse(stdout, validate)

    command = analyzer.docker_run_command

    def with_env(*a: Any, **k: Any) -> list[str]:  # --cli-env: an experiment's variables for the CLI
        return command(*a, **{**k, "env": {**(k.get("env") or {}), **env}})

    analyzer.parse_output = keep_usage
    analyzer.docker_run_command = with_env
    try:
        analysis = run_analysis(prompt, work / "prompt.txt", sandbox.image, sandbox.token_file, sandbox.login_file,
                                agent=sandbox.agent, bedrock=sandbox.bedrock, other_logins_from=sandbox.other_logins,
                                model=model or None, system_prompt_file=system_prompt)
    finally:
        analyzer.parse_output, analyzer.docker_run_command = parse, command
    return analysis, usage


def run_nova(prompt: str, client: Any, model_id: str, max_tokens: int, system_prompt: Path,
             reasoning: str = "") -> tuple[dict[str, Any], dict[str, Any]]:
    from cactus.bedrock import analyse_with_schema

    usage: dict[str, Any] = {}

    class Recorder:  # the call bedrock.py makes, with the usage kept for the cost estimate
        def converse(self, **kwargs: Any) -> dict[str, Any]:
            response = client.converse(**kwargs)
            usage.update(response.get("usage", {}))
            return response

    try:
        analysis = analyse_with_schema(Recorder(), model_id, system_prompt, SCHEMA_FILE, prompt,
                                       validate_analysis, max_tokens, reasoning)
    except Exception as e:
        e.usage = usage  # type: ignore[attr-defined]  # a failed answer was still paid for
        raise
    return analysis, usage


def nova_cost(model_id: str, usage: dict[str, Any]) -> float:
    key = "nova-2-lite" if "nova-2-lite" in model_id else next((k for k in ("micro", "lite", "pro", "premier") if k in model_id), "lite")
    price_in, price_out = NOVA_PRICES[key]
    return (usage.get("inputTokens", 0) * price_in + usage.get("outputTokens", 0) * price_out) / 1_000_000


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--engine", choices=("claude", "nova"), default="claude")
    parser.add_argument("--model", default="", help="claude: the CLI's --model (default: its own); nova: the model id")
    parser.add_argument("--profile", help="nova: the AWS profile that calls Bedrock")
    parser.add_argument("--region", default="eu-west-1")
    parser.add_argument("--max-tokens", type=int, default=0, help="nova: the output limit (default: bedrock.py's)")
    parser.add_argument("--system-prompt", type=Path, default=SYSTEM_PROMPT_FILE,
                        help="a variant of the analysis prompt to try (default: the one cactus uses)")
    parser.add_argument("--reasoning", choices=("none", "low", "medium", "high"),
                        help="nova 2: extended thinking at this effort (default: the report's, with the report's model)")
    parser.add_argument("--cli-env", nargs="*", default=[], metavar="NAME=VALUE",
                        help="claude: environment variables for the sandbox's CLI, to try a setting")
    parser.add_argument("--only", nargs="*", help="scenario names")
    parser.add_argument("--repeat", type=int, default=1)
    parser.add_argument("--out", default="analysis-eval-out", help="where the answers and results.json go")
    parser.add_argument("--dump", help="write the prompts to this directory and stop")
    parser.add_argument("--budget-usd", type=float, default=2.0, help="nova: stop once the estimated spend passes this")
    args = parser.parse_args()

    chosen = [s for s in SCENARIOS if not args.only or s.name in args.only]
    if args.dump:
        out = Path(args.dump)
        out.mkdir(parents=True, exist_ok=True)
        for s in chosen:
            (out / f"{s.name}.txt").write_text(build_prompt(s)[0], encoding="utf-8")
        print(f"{len(chosen)} prompts in {out}")
        return 0

    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    client, model_id, max_tokens, reasoning = None, args.model, args.max_tokens, ""
    if args.engine == "nova":
        import boto3

        from cactus.bedrock import REPORT_MAX_TOKENS, REPORT_MODEL, REPORT_REASONING, inference_profile

        client = boto3.Session(profile_name=args.profile, region_name=args.region).client("bedrock-runtime")
        model_id = inference_profile(args.model or REPORT_MODEL, args.region) if "." not in (args.model or "")[:3] else args.model
        max_tokens = max_tokens or REPORT_MAX_TOKENS
        reasoning = args.reasoning or (REPORT_REASONING if not args.model else "none")
        reasoning = "" if reasoning == "none" else reasoning
        model_id += f" (reasoning {reasoning})" if reasoning else ""
    results, spent, passed, total = [], 0.0, 0, 0
    for s in chosen:
        for run in range(args.repeat):
            if args.engine == "nova" and spent >= args.budget_usd:
                print(f"budget of {args.budget_usd} USD reached, stopping")
                break
            prompt, _ = build_prompt(s)
            began = time.monotonic()
            try:
                if args.engine == "claude":
                    analysis, usage = run_claude(prompt, out, args.model, args.system_prompt, dict(v.split("=", 1) for v in args.cli_env))
                else:
                    analysis, usage = run_nova(prompt, client, model_id.split(" ")[0], max_tokens, args.system_prompt, reasoning)
                    usage["cost_usd"] = nova_cost(model_id, usage)
                error = None
            except Exception as e:  # one failed scenario must not stop the set
                analysis, usage, error = None, getattr(e, "usage", {}), str(e)[:500]
                if args.engine == "nova":
                    usage["cost_usd"] = nova_cost(model_id, usage)
            spent += usage.get("cost_usd") or 0.0
            checks = score(s, analysis) if analysis else [("answered", False)]
            ok = sum(1 for _c, p in checks if p)
            passed, total = passed + ok, total + len(checks)
            tag = f"{s.name}#{run}" if args.repeat > 1 else s.name
            (out / f"{tag}.json").write_text(json.dumps({"analysis": analysis, "error": error, "usage": usage},
                                                        indent=1, ensure_ascii=False), encoding="utf-8")
            results.append({"scenario": tag, "passed": ok, "checks": len(checks), "error": error, "usage": usage,
                            "seconds": round(time.monotonic() - began), "failed": [c for c, p in checks if not p]})
            mark = "OK  " if ok == len(checks) else "FAIL"
            print(f"{mark} {tag:28} {ok}/{len(checks)}  {', '.join(c for c, p in checks if not p) or ''}"
                  f"{'  ERROR ' + error[:200] if error else ''}", flush=True)
    summary = {"engine": args.engine, "model": model_id or "(CLI default)", "passed": passed, "checks": total,
               "accuracy": round(100 * passed / total, 1) if total else 0, "scenarios_all_passed":
               sum(1 for r in results if r["passed"] == r["checks"]), "scenarios": len(results),
               "estimated_cost_usd": round(spent, 4), "results": results}
    (out / "results.json").write_text(json.dumps(summary, indent=1), encoding="utf-8")
    print(f"\n{summary['model']}: {passed}/{total} checks ({summary['accuracy']}%), "
          f"{summary['scenarios_all_passed']}/{len(results)} scenarios fully right, ~{spent:.4f} USD")
    return 0


if __name__ == "__main__":
    sys.exit(main())
