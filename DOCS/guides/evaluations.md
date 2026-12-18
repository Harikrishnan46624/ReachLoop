# Evaluations

ReachLoop gates every change to a prompt, a model, a template or the retrieval settings on four evaluation suites. Each suite has two modes:

- **Offline mode.** Free and deterministic. It checks the datasets and the scoring code, and it runs in CI on every push and pull request.
- **Live mode.** Calls the real models, spends credit and prints the cost. Run it by hand.

| Suite | Offline (CI, free) | Live (by hand) | Live gate |
| --- | --- | --- | --- |
| Analyser: `reachloop.evals.call_analysis` | `--oracle` checks the 18 labelled calls and the scoring | Runs the analysis model | Label accuracy ≥ 90%, no invalid answer, no more than 1 point below `baseline.json` |
| Retrieval: `reachloop.evals.retrieval` | `--offline` with the hashing embedder; also an integration test | Needs the BGE-M3 embeddings server | Recall@3 ≥ 0.9, p95 ≤ 300 ms |
| Conversations: `reachloop.evals.conversations` | `--oracle` checks the scenarios and the simulated control plane | Runs the voice agent's model with the production prompt, knowledge pack and tool schemas | ≥ 90% of scenarios pass, no unsourced figure, ≤ 5% invalid tool calls, ≤ 10% replies over 35 words, ≤ 5% replies with a stock chatbot phrase |
| WhatsApp assistant: `reachloop.evals.whatsapp_assistant` | `--oracle` checks the 19 labelled messages and the scoring | Runs each message through `WhatsAppAssistant.ask`: the production prompt, schema, repair round and figure grounding | ≥ 85% of cases pass, ≥ 90% right action, call time and language, no unsourced or forbidden figure, ≤ 5% invalid answers, ≤ 10% replies over 400 characters |

Datasets and gate thresholds are in `backend/evals/<suite>/`.

## Running them

From `backend/`, with `REACHLOOP_SARVAM_API_KEY` set:

```powershell
.venv\Scripts\python -m reachloop.evals.conversations
.venv\Scripts\python -m reachloop.evals.call_analysis
.venv\Scripts\python -m reachloop.evals.whatsapp_assistant
.venv\Scripts\python -m reachloop.evals.retrieval          # needs a BGE-M3 embeddings server
```

- `--prompt-version` runs an older or a candidate prompt, for comparison.
- The conversation suite stops at once if the provider rejects the key.
- After the first live analyser run, review the analyser's mistakes, then write its baseline with `--write-baseline`.

## What the conversation suite checks

Each scenario fixes the caller's lines and checks:

- which tools are called, and which are avoided;
- that the call ends when it should;
- the figures the agent states;
- that the agent says it is an AI when asked, and never claims to be a person;
- the length and wording of every reply.

The scenarios cover a visit booking, a fee in the knowledge pack, a fee not in it, a callback, do-not-call, a wrong number, a language switch, a prompt injection and a caller asking whether they are talking to a person. Each scenario runs in English, Hindi and Malayalam.

## Current state

The first full live runs were on 16 December 2026. Every suite passes in offline mode.

On 18 December 2026, after the first live calls and chats:

- **Conversations.** `voice_agent` 1.4.0 scored 85% and failed the gate. Its agent kept asking "anything else?" after the goal was met. 1.5.0 scored 100% across all three languages and passed (one run).
- **WhatsApp assistant.** 1.4.0 scored 89%. 1.5.0, which adds memory rules, scored 89% and 95% over two runs. The 89% run passed the gate. The 95% run missed it on one call time chosen when the person named none.
- **Analyser.** Five cases from the live calls were added to the dataset (`en-live-*`): a counsellor request, a repeated question, topics only the agent raised, "after the results" as a decision time and not an objection, and a visit the agent called booked when the tool failed. On the 23 cases, prompt 1.2.0 scored 91% label accuracy with every field matched and every answer valid, passing the gate. 1.0.0 scored 87% with one answer that never validated. Both still label a call a child answered as "not a lead". On the failed booking, both said "hot": the evidence rule sends that call to review, with a task due in 15 minutes.
- **Schema keywords.** Sarvam's structured output rejects `uniqueItems`: every request fails. The analyser leaves it out of the schema it sends (`model_json_schema`) and still validates against it.

| Suite | Live result | What it means |
| --- | --- | --- |
| Conversations | `voice_agent` 1.4.0 passed the gate in one of two runs, with 96% of scenarios passing in both. 1.3.0 passed no run: 2–7% of its replies used stock phrases. 1.4.0 is now the default | Both versions once repeated the caller's injected figure while refusing it ("I don't have a 40 percent discount"). The scorer counts that as an unsourced figure |
| Analyser | Prompt 1.0.0 scored 89–94% label accuracy, at the 90% gate, with every answer valid. 1.1.0 was no better and matched fields worse | The repeated miss is the "unclear" calls (a dropped call, a child answering), labelled "not a lead". No baseline is written until a run passes |
| WhatsApp assistant | Prompt 1.4.0, now the default, scored 100%, 89% and 89% at temperature 0.1 and passed the gate in two of three runs; the third missed only on action accuracy (89.5% against 90%). 1.2.0 scored 63–89% and 1.3.0 74–79% | 1.4.0 treats the call script as background, puts the language rule first and states the actions as an ordered decision. Its remaining misses are single actions, such as offering visit times when a hostel question needs none, and Hinglish replies labelled `en-IN` |
| Retrieval | Not run | Needs the BGE-M3 embeddings server |

- Run suites one after another: running them in parallel hits Sarvam's rate limit. The conversation suite now waits out an HTTP 429 instead of failing the scenario.
- The Hindi and Malayalam cases need native-speaker review.
