# 0044 - Ambiguity hints and clarification continuation live in the first message

Status: accepted (2026-12-07)

## Context
The semantic layer lists ambiguous terms with a policy (clarify or default). The model
should follow it without the system prompt changing per question (prompt caching), and a
reply like "billings" must continue the question the user asked earlier (ADR 0005).

## Decision
The run message gets an `ambiguity_hints` block for the terms found in the question (word
match against the layer), with policy, candidates, default and note. When the previous run in
the thread ended in `needs_clarification`, a `pending_clarification` block carries the
original question, the clarifying question and its options, and clarify-policy hints become
`already_clarified` so the model does not ask again. The classifier sees the clarifying
exchange too. `ask_clarification` requires a question and at least two options. The
decision to ask or assume remains the model's; the hints make the policy explicit.

## Consequences
The system prompt and tool list stay byte-identical across runs. A wrong word match only
adds a hint the model can ignore.
