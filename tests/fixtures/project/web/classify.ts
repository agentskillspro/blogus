import Anthropic from "@anthropic-ai/sdk";

const anthropic = new Anthropic();
const SYSTEM_PROMPT = "Classify the ticket as bug, billing or question. Reply with one word.";

export async function classify(ticket: string) {
  const msg = await anthropic.messages.create({
    model: "claude-haiku-4-5",
    max_tokens: 5,
    system: SYSTEM_PROMPT,
    messages: [{ role: "user", content: ticket }],
  });
  return msg.content;
}
