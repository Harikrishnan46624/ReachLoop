# Caching

Calls and WhatsApp keep answering the same questions: courses, fees, the campus location. Two caches make those answers cheaper and faster, and neither can change what is said.

| Cache | Where | What it saves | Status |
| --- | --- | --- | --- |
| Prompt cache | Sarvam, automatic | The approved knowledge pack and the rules are sent on every turn; Sarvam bills the repeated part at ₹0.25 instead of ₹10 per million tokens | Built: prompts are laid out for it |
| Knowledge-search cache | Redis, shared by every process | The embedding call, the vector and full-text search and the rerank, when a question was searched before | Built |
| Semantic cache (similar questions share an answer) | – | – | Not built: only if the hit rates below show a need |

## The prompt cache

Every prompt puts what is the same for a whole campaign first and what changes last:

1. The system part: persona, rules, the campaign's steps, and the knowledge pack (the fact sheet the institution approved).
2. Then the person: contact details, memory, the conversation so far, the latest message.

An approved knowledge set never changes (revising one makes a new set), so the first part is byte-for-byte the same on every turn of a campaign and Sarvam serves it from its prompt cache. Keep it that way: a prompt change that puts anything about the person, or the time, above the knowledge pack makes every turn pay full price. The live voice agent runs inside Sarvam's app, which caches its own instructions the same way.

`reachloop cache stats` reports the share of prompt tokens served from the cache, per kind of model call. It rises with traffic: the provider keeps a prefix for a few minutes, so a quiet development machine shows a lower share than a running campaign.

## The knowledge-search cache

During a call the agent asks `lookup_knowledge` when the pack does not answer a question; on WhatsApp the assistant searches the documents for each message. Both go through `KnowledgeService.search_cached`, which looks in Redis first.

| Rule | Why |
| --- | --- |
| Only approved (or retired) sets are cached | They never change, so a cached result never goes stale and nothing needs invalidating. Draft sets are searched every time |
| A search that fell back is not cached | When the query could not be embedded in time, or the reranker failed, the answer is still given but not kept, so a degraded result is not served for a day |
| The key is the workspace, the set, and a SHA-256 of the question | A question is never stored in Redis, only its hash. One workspace can never read another's entries |
| The embedding model, the reranker and the passage count are in the hash | Changing any of them starts afresh |
| Spelling variants share an entry, different questions never do | Case, Unicode form, spacing and the punctuation around the question are ignored; "B.Com fees" and "BBA fees" stay apart |
| Entries live 24 hours (`REACHLOOP_KNOWLEDGE_CACHE_TTL_SECONDS`) | Only bounds how long a deleted workspace's passages could stay; `cache purge` removes them at once |
| A hit records no embedding cost | No embedding was made |

Calls and WhatsApp share the cache, so a question searched on one is answered from the cache on the other when it is worded the same. In practice the agent writes its lookups in English and people write in their own words, so most hits come from many calls asking the same thing.

**What is never cached:** anything about a person (messages, memory, contact details, call outcomes), and anything the model generated. Redis holds passages from the institution's own approved documents and nothing else.

## Failing open

The cache is an accelerator. Without it every answer comes from PostgreSQL exactly as before:

- `REACHLOOP_REDIS_URL` unset: nothing is cached.
- Every Redis read and write waits at most `REACHLOOP_REDIS_TIMEOUT_MS` (100 ms) and never raises. There are no client-side retries.
- After five failures in a row a circuit breaker skips Redis for 30 seconds, then lets one request try again. An outage costs a few requests one timeout each; the rest pay nothing.
- `/readyz` reports `"cache": "ok" | "unreachable" | "off"` but never fails on it, so a Redis outage does not take API instances out of rotation.
- One warning is logged when Redis starts failing and one line when it answers again.

## Running it

```powershell
docker compose up -d postgres redis
# .env
REACHLOOP_REDIS_URL=redis://:reachloop-dev@127.0.0.1:6380/0
```

Use `127.0.0.1`, not `localhost`: on Windows `localhost` tries IPv6 first and every new connection waits about two seconds. The development Redis listens on 127.0.0.1:6380 only, keeps nothing on disk and drops the least recently used keys at 256 MB. The integration tests use database 15 of the same Redis (`REACHLOOP_TEST_REDIS_URL`) and skip that test when Redis is not running; the API container in tests never uses the developer's Redis.

| Command | Does |
| --- | --- |
| `python -m reachloop.cli cache ping` | Checks that the cache answers |
| `python -m reachloop.cli cache stats [--days 7] [--workspace <id>]` | Knowledge-search hits, misses and skips per channel and day, with hit rates; the prompt-cache share per kind of model call |
| `python -m reachloop.cli cache purge --workspace <id>` | Deletes every cached entry of one workspace, for example when the workspace is deleted |

In `cache stats`, `hit_rate` is hits / (hits + misses); `skip` counts searches that could not be cached (a draft set, or a search that fell back).

## Production

| Setting | Value |
| --- | --- |
| Service | Managed Redis or Valkey in the Mumbai region (ElastiCache or Memorystore), in the private subnets, no public endpoint |
| `REACHLOOP_REDIS_URL` | `rediss://:<password>@<host>:<port>/0`. The settings refuse anything without TLS and a password when `REACHLOOP_ENV=prod`. Keep it in the secrets manager: the URL holds the password |
| Memory policy | `maxmemory-policy allkeys-lru`, size it so evictions stay rare (watch `evicted_keys`) |
| Persistence | Off. Everything in it can be rebuilt; a restart only costs a few misses |
| High availability | A replica in a second zone is enough; the application survives a full outage either way |
| Connections | One pool per process, `REACHLOOP_REDIS_MAX_CONNECTIONS` (50) each |

Alert on a sustained `"cache": "unreachable"` in `/readyz` or on the "cache read failed" warning, not on single blips.

## When to add a semantic cache

A semantic cache would match questions by meaning ("fee for commerce" and "how much is B.Com"), and could serve wrong figures when two questions are close but differ ("B.Com fees" and "B.Com hostel fees"). Consider it only when `cache stats` over a few weeks of real traffic shows both of these:

- a low knowledge-search hit rate on calls, with the same questions worded differently, and
- knowledge search or its embedding call showing up in call latency or cost.

It would need its own evaluation set of question pairs that must and must not match, and a similarity threshold tuned on it, before it answers anyone.
