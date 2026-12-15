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

- Every suite passes in offline mode.
- None has passed a live run.
- No baselines exist yet: the analyser's `baseline.json` and the first live conversation and retrieval reports will come from the first live runs.
- The Hindi and Malayalam cases need native-speaker review.
