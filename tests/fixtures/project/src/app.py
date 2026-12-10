from openai import OpenAI

client = OpenAI()

SYSTEM_PROMPT = "You are a support agent for Acme. Answer only from the docs provided."


def answer(question: str, docs: str) -> str:
    resp = client.chat.completions.create(
        model="gpt-5",
        messages=[
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": f"Docs:\n{docs}\n\nQuestion: {question}"},
        ],
    )
    return resp.choices[0].message.content
