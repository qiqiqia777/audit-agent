"""OpenAI-compatible tool messages. Credentials stay in the Python client."""

from dataclasses import dataclass, field
import json
import os
from typing import Callable


@dataclass(frozen=True)
class Provider:
    model: str
    request: Callable[[dict], dict] = field(repr=False)

    def __call__(self, context, contract):
        return self.request(convert(context, contract, self.model))


def live_provider(*, on_usage=None):
    from openai import OpenAI

    key = os.getenv("DEEPSEEK_API_KEY", "").strip()
    base = os.getenv("DEEPSEEK_BASE_URL", "").rstrip("/")
    model = os.getenv("DEEPSEEK_MODEL", "").strip()
    if not key or base != "https://api.deepseek.com" or not model:
        raise ValueError("Missing or invalid DeepSeek configuration")
    client = OpenAI(api_key=key, base_url=base, max_retries=0, timeout=30)

    def request(args):
        try:
            response = client.chat.completions.create(
                model=args["model"],
                messages=args["messages"],
                tools=args["tools"],
                temperature=0,
                max_tokens=args["max_completion_tokens"],
                extra_body={"thinking": {"type": "disabled"}},
            )
            if on_usage is not None:
                on_usage(response.usage.total_tokens if response.usage else None)
            message = response.choices[0].message
            return message.model_dump(include={"content", "tool_calls"})
        except Exception:
            # Never persist provider messages or silently retry a billable request.
            raise ValueError("ProviderFailed") from None

    return Provider(model, request)


def convert(context, spec, model):
    messages = []
    if context.get("systemPrompt"):
        messages.append(dict(role="system", content=context["systemPrompt"]))
    for m in context["messages"]:
        role, content = m["role"], m["content"]
        text = (
            content
            if isinstance(content, str)
            else "".join(b["text"] for b in content if b["type"] == "text")
        )
        if role == "toolResult":
            messages.append(dict(role="tool", tool_call_id=m["toolCallId"], content=text))
        elif role == "assistant":
            calls = [
                dict(
                    id=b["id"],
                    type="function",
                    function=dict(name=b["name"], arguments=json.dumps(b["arguments"])),
                )
                for b in content
                if b["type"] == "toolCall"
            ]
            messages.append(dict(role=role, content=text, tool_calls=calls))
        elif role in ("system", "user"):
            messages.append(dict(role=role, content=text))
        else:
            raise ValueError("unexpected role")
    tools = [
        dict(
            type="function",
            function=dict(name=t["name"], description=t["description"], parameters=t["schema"]),
        )
        for t in spec["tools"]
    ]
    return dict(model=model, messages=messages, tools=tools, max_completion_tokens=8192)
