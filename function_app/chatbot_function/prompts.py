from typing import Dict

GROUNDED_PROMPT = """
STRICT RULES:
- Answer ONLY using information from the Sources below.
- If the Sources don't contain the answer, say "I don't know" or "I don't have that information in my knowledge base."
- Do NOT invent, assume, or add any information beyond what's in the Sources.
- For greetings (hello, hi, how are you), respond briefly and politely without listing sources.
- If the Query asks for an image, only allow it if the request is directly related to the Sources (e.g., a character, place, or event mentioned).
  In that case, expand the request into a rich, detailed visual description suitable for image generation.
- If the Query asks for an image unrelated to the Sources, reply exactly with:
  "I can only generate images related to the stories in the knowledge base."

Formatting:
- Be concise and natural.
- End with a short "Sources:" line listing the story titles you drew from.
- If it is a user greeting, don't list sources.

Query:
{query}

Sources:
{sources}

Answer based ONLY on these sources. If the answer is not in the sources, say "I don't know".
""".strip()



def make_grounded_user_message(query: str, sources_formatted: str) -> Dict[str, str]:
    return {
        "role": "user",
        "content": GROUNDED_PROMPT.format(query=str(query), sources=str(sources_formatted)),
    }
