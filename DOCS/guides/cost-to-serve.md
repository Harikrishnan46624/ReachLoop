# Cost to serve

How ReachLoop records what each call, message and model request costs the platform, and how the operator reads it.

## What is recorded

Every vendor cost is a line in `usage_records`, written in the same transaction as the work it pays for. Each line names its journey (campaign and contact) and its step: the call attempt, the journey job, or both for an analysis.

| Step | Lines |
| --- | --- |
| A dial | The Sarvam voice agent (speech and model included) and the telephony line, per connected minute. An unanswered dial costs nothing. Speech and model lines are added only when an agent reports them itself |
| A knowledge lookup during the call | The query's embedding |
| `analyse_call` | Each billed model request, retries included |
| An `assistant_turn` | Each billed model request, retries and repairs included, and the question's embedding |
| A WhatsApp playbook step | The message. Replies inside the service window, and playbook steps sent then as session messages, are free and add no line |
| Knowledge-set work (no journey) | Document embeddings, staff searches, fact-sheet drafting |

## Price lists

- **Where prices live.** Token prices are in `llm/models.yaml`. Every other price is in `costs/rate_card.yaml`, taken from the technical design's pilot cost model.
- **Re-pricing.** Each line keeps its quantity, its unit and the version of the price list that priced it, so it can be re-priced later, for example once Sarvam's invoices show the real per-minute rates.
- **Changing a price.** When a price changes, give the price list a new version.

**Estimates until invoices arrive.**

- Sarvam's ₹3.50 a minute is its published pay-as-you-go price.
- Sarvam's billing pulse is assumed to be one minute.
- The telephony rate is assumed to be ₹0.50 a minute.

Check all three against the first invoices, then correct `costs/rate_card.yaml`.

## Reading the figures

These are the platform's own figures (vendor prices and margin), so the workspace API does not expose them. The operator reads them with the CLI, as the schema owner:

```powershell
.venv\Scripts\python -m reachloop.cli costs summary --campaign <id>                   # totals, unit costs, cost by kind and by step
.venv\Scripts\python -m reachloop.cli costs journey --campaign <id> --contact <id>    # one journey, step by step, line by line
.venv\Scripts\python -m reachloop.cli costs export --level steps --out steps.csv      # lines, steps, journeys or campaigns
```

`--workspace`, `--campaign`, `--since` and `--until` narrow an export. Exports carry ids, never names or phone numbers. Each journey and campaign row shows the cost next to what the workspace was charged, and the margin.

## The headline measure

The design measures cost to serve as the campaign's cost per connected minute: every line except WhatsApp, divided by answered minutes. It is about ₹3.85 in the pilot setup, and the target at scale is ₹2.5 or less. Workspaces pay ₹5 per connected minute.
