# ReachLoop documentation

| Read | For |
| --- | --- |
| **Architecture** | |
| [Architecture index](architecture/README.md) | System architecture, workflows, deployment, diagrams and the overview deck |
| **Guides** | |
| [Campaigns](guides/campaigns.md) | A campaign from draft to follow-up through the API; own numbers or the platform's; analysis and the playbook |
| [Voice calls](guides/voice-calls.md) | Setting up the Sarvam agent app, test calls, incoming calls, what happens during a call, the agent's tools, results and billing |
| [WhatsApp](guides/whatsapp.md) | Sending and routing, templates, conversations, Flows and the WhatsApp assistant |
| [Evaluations](guides/evaluations.md) | The four evaluation suites, their gates and how to run them |
| [Cost to serve](guides/cost-to-serve.md) | Usage lines, price lists and the operator's cost reports |
| [Data API and webhooks](guides/data-api.md) | Sharing a workspace's data with its own CRM or warehouse: data keys and scopes, paging, the change feed, signed webhooks, and the rules for integrators |
| [Growth and savings](guides/growth-and-savings.md) | Visit attendance, admission stages and cost per admission, lead scores, counsellors, lead sources, WhatsApp first, A/B tests, reactivation and Insights |
| [Caching](guides/caching.md) | The prompt cache, the shared Redis knowledge-search cache, failing open, and when a semantic cache would be worth it |
| [Platform admin](guides/platform-admin.md) | Running every workspace: platform keys, suspending, credit, keys, support access to a workspace, platform-wide pause switches and health |
| [Language-model traces](guides/llm-tracing.md) | Langfuse, self-hosted: turning it on locally, what each trace holds (steps, tokens, cost, prompt version), why what people said stays out by default, and production |
| [Logs](guides/logging.md) | Where each process logs (the `app_logs` table, files, console), the line and its events, answering a client's question from one id, `reachloop logs`, analysis and what never goes in a log |
| **Reference** | |
| [Rule enforcement](reference/rule-enforcement.md) | Every compliance, safety and data rule, and the code that enforces it |
| [Decisions and known gaps](reference/decisions-and-known-gaps.md) | Design decisions to revisit, and what must close before real traffic |
| [Data API contract](reference/data-api.openapi.json) | The OpenAPI document integrators build against; regenerate it with `reachloop data-api-spec` |
| [Web console](../frontend/README.md) | Running, building and the behaviour of the staff console |
| **Gate 2 reviews** | |
| [Gate 2 reviews](reviews/README.md) | The steps that need people or accounts: the WhatsApp number check, the native-speaker review pack, the legal review |
| [Legal review brief](reviews/legal-review-brief.md) | For counsel: AI disclosure wording, the calling-number waiver, WhatsApp call-back consent |
| **Specs** | |
| [Visit-to-admission tracking](specs/visit-to-admission-tracking.md) | The design behind attendance, admission stages and cost per admission |
| **Original design** | |
| [Product idea](PRODUCT%20IDEA.docx), [technical design](TECHNICAL%20DOC.docx) | The original brief and design. The technical design still describes the earlier LiveKit voice stack |

Update the page that describes a behaviour in the same pull request as the code change.
