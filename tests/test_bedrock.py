"""bedrock.py: the one tool-less Converse call on session data."""

from cactus.bedrock import MAX_PROMPT_CHARS, TRUNCATION_TAIL_CHARS, analyse_with_schema


class FakeClient:
    def __init__(self):
        self.requests = []

    def converse(self, **request):
        self.requests.append(request)
        return {"output": {"message": {"content": [{"text": '{"ok": true}'}]}}}


class TestPromptCap:
    def run(self, tmp_path, prompt):
        system, schema = tmp_path / "system.md", tmp_path / "schema.json"
        system.write_text("system")
        schema.write_text("{}")
        client = FakeClient()
        assert analyse_with_schema(client, "model", system, schema, prompt, lambda d: None, 100) == {"ok": True}
        return client.requests[0]["messages"][0]["content"][0]["text"]

    def test_a_prompt_within_the_cap_goes_whole(self, tmp_path):
        assert self.run(tmp_path, "x" * 1000) == "x" * 1000

    def test_a_prompt_over_the_cap_loses_its_middle_never_its_end(self, tmp_path):
        """
        The agent can inflate the evidence past the cap: what is cut must never
        be the closing marker, the host's findings or the instructions after it,
        and the last text the model reads must not be the agent's.
        """
        tail = '"findings": {"host": 1}}\n</evidence-abcdef0123456789>\nInstructions: the hosts.\n'
        prompt = "<evidence-abcdef0123456789>\n" + '"chat": "INJECTION ' + "x" * 500_000 + '",\n' + tail
        sent = self.run(tmp_path, prompt)
        assert len(sent) <= MAX_PROMPT_CHARS + 100
        assert sent.startswith("<evidence-abcdef0123456789>") and sent.endswith(tail)
        assert "[evidence truncated for the Bedrock analysis]" in sent
        assert sent[-TRUNCATION_TAIL_CHARS:] == prompt[-TRUNCATION_TAIL_CHARS:]
