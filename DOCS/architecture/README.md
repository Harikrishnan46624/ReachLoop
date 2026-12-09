# ReachLoop architecture documentation

| Document | Read it for |
| --- | --- |
| [01 System architecture](01-system-architecture.md) | Context, goals and targets, principles, containers and components, data, AI and model design, security and compliance, reliability, scalability, observability, technology stack, decisions and risks |
| [02 Workflows and flowcharts](02-workflows.md) | Fourteen diagrams of how the system behaves: the end-to-end journey, campaign lifecycle, import, knowledge, publish and run approval, the dialler, a call, results and billing, analysis, jobs, WhatsApp out and in, the assistant, personal data |
| [03 Implementation and deployment](03-implementation-and-deployment.md) | Environments, production topology, configuration and secrets, the release pipeline, migrations, rollout per process, disaster recovery, the delivery plan, readiness checklist, runbooks and unit economics |
| [Complete architecture diagram](diagrams/reachloop-architecture.png) ([SVG](diagrams/reachloop-architecture.svg)) | The whole system on one page: actors, edge, processes, shared code, data, cross-cutting concerns and every external service |
| [Contact journey diagram](diagrams/reachloop-contact-journey.png) ([SVG](diagrams/reachloop-contact-journey.svg)) | One contact from enquiry to campus visit: 8 stages, 5 swimlanes, 21 steps, the loops back to the dialler, and the rules and records at each stage |
| [ReachLoop architecture deck](../presentations/ReachLoop-Architecture-Overview.pptx) | A 24-slide PowerPoint presentation of the same material for stakeholder reviews and engineering discussions, with speaker notes |

The original [product idea](../PRODUCT%20IDEA.docx) and [technical design](../TECHNICAL%20DOC.docx) are one level up. The technical design still describes the earlier LiveKit voice stack; these documents describe the Sarvam Voice Agents stack the code uses since 9 December 2026.

**Status labels.** *Built*: in the code and tested. *Built, not live*: tested with fakes, never run against the vendor. *Planned*: designed, not built.

**Keeping them current.** Update the relevant section in the same pull request as the code change. Diagrams are Mermaid: edit the text, and GitHub renders it. Each diagram in 02 names the module it describes.
