"""
Amazon Nova through Bedrock: the analyses with `analysis.engine: bedrock`.

With the `bedrock` engine the report, the AI review of permission requests and
live monitoring do not run Claude, so they cost no Claude tokens: they run the
cheapest Nova model that does each job, as one tool-less Converse call from the
host on `analysis.profile` (no container: a Converse call without tools can do
nothing but answer). The same prompts and JSON schemas as the Claude sandbox,
the evidence wrapped in the same nonce, the answer validated by the same code:

- the review of a permission request and a monitoring window are short,
  bounded judgements: Nova Micro, the least expensive Nova text model
  (128k-token context);
- the report reads a whole session's evidence and must weigh it as a whole:
  Nova 2 Lite with low-effort reasoning. Nova Lite (v1) was cheaper, but on the
  made-up sessions of tests/analysis_eval it missed every planted instruction
  and reported requested work as missing; Nova 2 Lite without reasoning still
  missed hidden work and refused connections now and then.

The engine is a choice, whatever `auth` is (with `auth: bedrock` the default
engine, the agent's CLI in the sandbox, already runs on Bedrock): for anyone
who would rather not spend Claude or OpenAI tokens on analyses. Naming
`analysis.profile` chooses it.
"""

from pathlib import Path
from typing import Any, Callable

from .analyzer import BEDROCK_REFUSALS, AnalysisError, AnalysisRefused, declined, json_object_in, with_schema

# Nova text models are served through cross-region inference profiles: the id
# gets the region's geography as a prefix (`eu.amazon.nova-micro-v1:0`).
REVIEW_MODEL = "amazon.nova-micro-v1:0"
REPORT_MODEL = "amazon.nova-2-lite-v1:0"
REPORT_REASONING = "low"
REVIEW_MAX_TOKENS = 1500
REPORT_MAX_TOKENS = 8000  # the reasoning counts as output: about 2000 tokens in all on the evaluation's sessions

# Nova's context is large but the evidence can be larger; the report already
# caps events and chat, and this is the last line of defence.
MAX_PROMPT_CHARS = 350_000
TRUNCATION_TAIL_CHARS = 60_000  # kept from a prompt over the cap (analyse_with_schema)


class BedrockError(Exception):
    """The Bedrock analysis could not run or produced nothing usable."""


def response_object(body: dict[str, Any]) -> dict[str, Any]:
    """
    The JSON object a Converse response carries.

    Raises:
        BedrockError: the model answered with something that is not a JSON object.
    """
    try:
        blocks = body["output"]["message"]["content"]
        text = "".join(b.get("text", "") for b in blocks if isinstance(b, dict)).strip()
    except (KeyError, TypeError) as e:
        raise BedrockError(f"unexpected Bedrock response shape: {e}") from e
    try:
        return json_object_in(text)
    except AnalysisError as e:
        raise BedrockError(str(e)) from e


def response_text(body: Any) -> str:
    """A Converse response's text, '' when it has another shape (response_object says why)."""
    try:
        blocks = body["output"]["message"]["content"]
        return "".join(str(b.get("text", "")) for b in blocks if isinstance(b, dict)).strip()
    except (KeyError, TypeError):
        return ""


def inference_profile(model: str, region: str) -> str:
    """
    The cross-region inference profile of a Nova model for a region: us., eu.
    or apac. Nova 2 has no apac. profile: there it is the global. one, which
    may serve the request from any commercial region.
    """
    geography = "eu" if region.startswith("eu-") else "apac" if region.startswith("ap-") else "us"
    if geography == "apac" and model.startswith("amazon.nova-2"):
        geography = "global"
    return f"{geography}.{model}"


def analysis_client(config: Any) -> tuple[Any, str]:
    """
    A `bedrock-runtime` client on `analysis.profile` (the host's own
    credentials: the analysis is the tool's operation, never the agent's), and
    its region.
    """
    import boto3

    session = boto3.Session(profile_name=config.analysis.profile,
                            region_name=config.analysis.region or config.region)
    region = session.region_name or "us-east-1"
    return session.client("bedrock-runtime", region_name=region), region


def analyse_with_schema(client: Any, model_id: str, system_prompt_file: Path, schema_file: Path, prompt: str,
                        validate: Callable[[Any], None], max_tokens: int, reasoning: str = "") -> dict[str, Any]:
    """
    One tool-less Converse call with a sandbox prompt (`sandbox/*.md`) and its
    schema, the answer validated like the Claude sandbox's. `reasoning` (Nova
    2: low, medium or high) turns on extended thinking, its text not part of
    the answer, and leaves the temperature at the model's default: the
    configuration tests/analysis_eval measured.

    Raises:
        BedrockError: the call failed, or the answer is not the object asked for.
    """
    system = with_schema(system_prompt_file.read_text(encoding="utf-8"), schema_file.read_text(encoding="utf-8"))
    if len(prompt) > MAX_PROMPT_CHARS:
        # The middle goes, never the end: the closing marker, the host's own
        # findings and the instructions after the evidence must reach the
        # model, and the last text it reads must not be the agent's.
        head = MAX_PROMPT_CHARS - TRUNCATION_TAIL_CHARS
        prompt = prompt[:head] + "\n... [evidence truncated for the Bedrock analysis] ...\n" + prompt[-TRUNCATION_TAIL_CHARS:]
    request: dict[str, Any] = {
        "modelId": model_id,
        "system": [{"text": system}],
        "messages": [{"role": "user", "content": [{"text": prompt}]}],
        "inferenceConfig": {"maxTokens": max_tokens, **({} if reasoning else {"temperature": 0.0})},
    }
    if reasoning:
        request["additionalModelRequestFields"] = {"reasoningConfig": {"type": "enabled", "maxReasoningEffort": reasoning}}
    try:
        response = client.converse(**request)
    except Exception as e:
        raise BedrockError(f"Bedrock {model_id} failed: {e}") from e
    # A filter or a guardrail stopped the answer, or the model only declined: the evidence made it refuse.
    stop = response.get("stopReason") if isinstance(response, dict) else None
    if stop in BEDROCK_REFUSALS:
        raise AnalysisRefused(f"Amazon Bedrock, {model_id}", f"stopReason {stop}")
    if declined(response_text(response)):
        raise AnalysisRefused(f"Amazon Bedrock, {model_id}", response_text(response))
    data = response_object(response)
    try:
        validate(data)
    except AnalysisError as e:
        raise BedrockError(f"{model_id} answered, but not as asked: {e}") from e
    return data
