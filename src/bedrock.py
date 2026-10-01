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
- the report reads a whole session's evidence, which can outgrow Micro's
  context: Nova Lite (300k tokens), still among the cheapest models on Bedrock.

The engine is a choice, whatever `auth` is (with `auth: bedrock` the default
engine, the agent's CLI in the sandbox, already runs on Bedrock): for anyone
who would rather not spend Claude or OpenAI tokens on analyses. Naming
`analysis.profile` chooses it.
"""

import json
from pathlib import Path
from typing import Any, Callable

from .analyzer import AnalysisError

# Nova text models are served through cross-region inference profiles: the id
# gets the region's geography as a prefix (`eu.amazon.nova-lite-v1:0`).
REVIEW_MODEL = "amazon.nova-micro-v1:0"
REPORT_MODEL = "amazon.nova-lite-v1:0"
REVIEW_MAX_TOKENS = 1500
REPORT_MAX_TOKENS = 5000  # the Nova v1 output limit

# Nova's context is large but the evidence can be larger; the report already
# caps events and chat, and this is the last line of defence.
MAX_PROMPT_CHARS = 350_000


class BedrockError(Exception):
    """The Bedrock analysis could not run or produced nothing usable."""


def _clip(value: Any, limit: int) -> str:
    text = "".join(ch if ch.isprintable() or ch == "\n" else " " for ch in str(value or "")).strip()
    return text[:limit]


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
    if text.startswith("```"):
        text = text.strip("`").split("\n", 1)[-1].rsplit("```", 1)[0]
    # Small models like to add a sentence before the object; take the object.
    start, end = text.find("{"), text.rfind("}")
    if start == -1 or end <= start:
        raise BedrockError(f"the model did not answer with a JSON object: {_clip(text, 300)}")
    try:
        data = json.loads(text[start:end + 1])
    except ValueError as e:
        raise BedrockError(f"the model's answer is not valid JSON: {e}") from e
    if not isinstance(data, dict):
        raise BedrockError("the model's answer is not a JSON object")
    return data


def inference_profile(model: str, region: str) -> str:
    """The cross-region inference profile of a Nova model for a region: us., eu. or apac."""
    geography = "eu" if region.startswith("eu-") else "apac" if region.startswith("ap-") else "us"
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
                        validate: Callable[[Any], None], max_tokens: int) -> dict[str, Any]:
    """
    One tool-less Converse call with a sandbox prompt (`sandbox/*.md`) and its
    schema, the answer validated like the Claude sandbox's.

    Raises:
        BedrockError: the call failed, or the answer is not the object asked for.
    """
    system = (system_prompt_file.read_text(encoding="utf-8")
              + "\n\nAnswer with ONE JSON object that follows this JSON schema, and nothing else "
                "(no prose, no code fences):\n" + schema_file.read_text(encoding="utf-8"))
    if len(prompt) > MAX_PROMPT_CHARS:
        prompt = prompt[:MAX_PROMPT_CHARS] + "\n... [evidence truncated for the Bedrock analysis]"
    try:
        response = client.converse(
            modelId=model_id,
            system=[{"text": system}],
            messages=[{"role": "user", "content": [{"text": prompt}]}],
            inferenceConfig={"maxTokens": max_tokens, "temperature": 0.0},
        )
    except Exception as e:
        raise BedrockError(f"Bedrock {model_id} failed: {e}") from e
    data = response_object(response)
    try:
        validate(data)
    except AnalysisError as e:
        raise BedrockError(f"{model_id} answered, but not as asked: {e}") from e
    return data
