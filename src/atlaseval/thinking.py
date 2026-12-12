"""Trial-local relay for clients that discard DeepSeek's opaque tool-turn field."""

import json


class ToolHistory:
    """Index one provider turn by its ordered call IDs. Never serialize this cache."""

    def __init__(self):
        self.turns = {}

    def restore(self, messages):
        restored = 0
        for message in messages:
            if message.get("role") != "assistant" or message.get("reasoning_content"):
                continue
            ids = tuple(call.get("id") for call in message.get("tool_calls") or ())
            if ids and all(isinstance(x, str) and x for x in ids) and ids in self.turns:
                value = self.turns[ids]
                if value is not None:
                    message["reasoning_content"] = value
                    restored += 1
        return restored

    def observe(self, records):
        parts, ids = [], {}
        for record in records:
            for choice in record.get("choices") or ():
                if choice.get("index", 0) != 0:
                    continue
                delta = choice.get("message") or choice.get("delta") or {}
                value = delta.get("reasoning_content")
                if isinstance(value, str):
                    parts.append(value)
                for n, call in enumerate(delta.get("tool_calls") or ()):
                    if isinstance(call.get("id"), str) and call["id"]:
                        ids[call.get("index", n)] = call["id"]
        if ids and parts:
            key = tuple(ids[i] for i in sorted(ids))
            value = "".join(parts)
            # A colliding ID must not join two workers' histories.
            self.turns[key] = value if self.turns.get(key, value) == value else None
        return any(parts)


def adapt_plan_schema(body):
    """DeepSeek JSON mode accepts json_object. Keep the native planner's schema and validator."""
    fmt = body.get("response_format") or {}
    if fmt.get("type") != "json_schema":
        return
    schema = fmt["json_schema"]["schema"]
    contract = "Return exactly one JSON object matching this schema.\n" + json.dumps(
        schema, ensure_ascii=False, separators=(",", ":")
    )
    messages = body["messages"]
    first = messages[0]
    if first.get("role") == "system" and isinstance(first.get("content"), str):
        first["content"] += "\n" + contract
    else:
        messages.insert(0, {"role": "system", "content": contract})
    body["response_format"] = {"type": "json_object"}
