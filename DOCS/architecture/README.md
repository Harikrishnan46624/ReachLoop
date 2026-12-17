# ReachLoop architecture documentation

| Document | Read it for |
| --- | --- |
| [01 System architecture](01-system-architecture.md) | Context, goals and targets, principles, containers and components, data, AI and model design, security and compliance, reliability, scalability, observability, technology stack, decisions and risks |
| [02 Workflows and flowcharts](02-workflows.md) | Nineteen diagrams of how the system behaves: the end-to-end journey, campaign lifecycle, import, knowledge, publish and run approval, the dialler, a call, the knowledge-search cache, incoming calls, results and billing, analysis, planning follow-ups, jobs, WhatsApp out and in, the assistant, data events and webhooks, platform holds, personal data |
| [03 Implementation and deployment](03-implementation-and-deployment.md) | Environments, production topology, configuration and secrets, the release pipeline, migrations, rollout per process, disaster recovery, the delivery plan, readiness checklist, runbooks and unit economics |
| [Complete architecture diagram](diagrams/reachloop-architecture.png) ([SVG](diagrams/reachloop-architecture.svg)) | The whole system on one page: actors (staff, platform admins, the operator, a school's own systems), edge, processes, shared code, data stores including the Redis cache, cross-cutting concerns and every external service |
| [Contact journey diagram](diagrams/reachloop-contact-journey.png) ([SVG](diagrams/reachloop-contact-journey.svg)) | One contact from enquiry (or a call to the school's line) to campus visit: 8 stages, 6 swimlanes, 23 steps, the loops back to the dialler, the events sent to the school's own systems, and the rules and records at each stage |
| [ReachLoop architecture deck](../presentations/ReachLoop-Architecture-Overview.pptx) | A 29-slide PowerPoint presentation for stakeholder reviews and engineering discussions, with speaker notes. Updated 17 December 2026: it covers inbound calls, admission tracking, growth and savings, the data API, platform admin, logs, tracing and the cache |

The original [product idea](../PRODUCT%20IDEA.docx) and [technical design](../TECHNICAL%20DOC.docx) are one level up. The technical design still describes the earlier LiveKit voice stack; these documents describe the Sarvam Voice Agents stack the code uses since 9 December 2026.

**Status labels.** *Built*: in the code and tested. *Built, not live*: tested with fakes, never run against the vendor. *Planned*: designed, not built.

**Keeping them current.** Update the relevant section in the same pull request as the code change.

- **Mermaid diagrams** in 01–03: edit the text, and GitHub renders it. Each diagram in 02 names the module it describes.
- **The two one-page diagrams** are drawn by [`diagrams/build_diagrams.py`](diagrams/build_diagrams.py) (standard-library Python). Edit the content there and run `python build_diagrams.py` from `diagrams/`; it writes both SVGs and renders the PNGs with a local Chrome or Edge (`CHROME_PATH` to point at another). Don't edit the SVGs by hand: the next run overwrites them.
