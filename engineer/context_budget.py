"""Context budget: estimate what a request costs and compact the bulky parts.

Measured on real requests, SolidWorks tool metadata dominates: 50 full tool
schemas plus a 203-entry capability index came to ~33k tokens while the actual
conversation was under 100. Compacting therefore targets that metadata first —
the model keeps an index it can act on and fetches full schemas on demand with
find_solidworks_tools.
"""
import json
import re

CJK = re.compile(r"[\u3000-\u9fff\uff00-\uffef]")
DEFAULT_CONTEXT_LIMIT = 64_000


def estimate_tokens(value):
    """Rough token count: CJK about one token per character, latin about four."""
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
    cjk = len(CJK.findall(text))
    return int(cjk + (len(text) - cjk) / 4)


def usage(parts):
    """Token estimate per named part, plus the total."""
    measured = {name: estimate_tokens(value) for name, value in parts.items() if value}
    return {"tokens": sum(measured.values()), "parts": measured}


def compact_tool_definition(row):
    """A tool's identity and required inputs, without the long prose and schema.

    Enough for the model to choose a tool and ask for its full schema; the
    nested JSON schema and multi-paragraph description are what cost the most.
    """
    schema = row.get("schema") or {}
    properties = schema.get("properties") or {}
    required = schema.get("required") or []
    inputs = {}
    for name in required or list(properties):
        spec = properties.get(name) or {}
        inputs[name] = spec.get("type") or ("object" if spec.get("properties") else "any")
    return {"name": row["name"],
            "verification": row.get("verification", ""),
            "brief": (row.get("description") or "").split("\n", 1)[0][:120],
            "required_inputs": inputs,
            "full_schema_via": "find_solidworks_tools"}


def compact_capability_index(index):
    """The capability index trimmed to name and a short purpose."""
    return {name: text[:80] for name, text in index.items()}