# 0013: GitHub API client: a small client on httpx

- Status: accepted
- Date: 2026-12-24
- Issue: #8

## Context
Ingestion (1.3) needs about 242,000 requests to three or four GitHub REST endpoints, spread over
about two days (0012). Over that many requests, dropped connections and server errors will happen.
A page that is skipped without an error becomes missing training data, and busy periods lose the
most because they have the most pages. The client therefore has to control when it waits, when it
retries and when it fails.

GitHub allows 5,000 requests per hour with a token. It also applies secondary limits to bursts,
and asks clients to send requests one at a time.

## Options considered
1. **A small client on httpx**
   - Pros: the waiting and failing rules are short, in one place and covered by tests; httpx has
     type hints, parses `Link` headers, and its `MockTransport` replays saved responses in tests
     without another library.
   - Cons: I write and maintain the retry and rate limit logic.
2. **PyGithub or githubkit**
   - Pros: cover the whole GitHub API with ready-made methods and types.
   - Cons: large for a few endpoints; their retry and waiting behavior would have to be learned,
     configured and tested to the same rules anyway.
3. **requests with urllib3 retries**
   - Pros: mature; backoff and `Retry-After` handling are built in.
   - Cons: no quota reserve, so the rate limit logic still has to be written; saved responses in
     tests need an extra library or a custom adapter.

## Decision
Option 1. Deciding when to wait and when to fail is the main work in this issue, and I want those
rules in code I can test and explain.

The rules:
- **Requests** go out one at a time per client. (Changed by 0014: ingestion runs several clients.)
- **Pagination** follows `Link: rel="next"` until there is none. If any page fails, the whole call
  fails. Partial results are never returned as if they were complete.
- **Quota**: when the remaining quota reaches a reserve, wait until the reset time.
- **Rate limit responses** (403 or 429): wait for `Retry-After` if present, otherwise until the
  reset time if the quota is 0, otherwise at least one minute, longer on each attempt.
- **Network errors and 5xx**: retry with exponential backoff and jitter, up to a maximum number
  of attempts, then raise.
- **Other 4xx**: raise at once. Retrying does not fix them.
- **Redirects**: raise. A redirect means a repository was renamed, and `configs/repos.yaml` should
  be corrected.
- **Conditional requests**: the caller passes a stored `ETag` and is told if nothing changed. The
  client does not store responses.
- **GraphQL** (added by 0014 for finish times): read-only queries follow the same rules, with their
  own quota. GitHub reports GraphQL errors with status 200. An object it doesn't have is returned
  as missing, and any other error raises.
- **Token**: read from `GITHUB_TOKEN`, sent only to `api.github.com`, and never logged.

Timeouts, attempt limits, backoff times and the reserve are set in `configs/`.

## Consequences
- Easier: a finished call means complete data; the wait and retry rules can be tested without
  network access or real waiting.
- Harder: changes in GitHub's rate limit behavior are mine to track; one request at a time puts a
  floor on backfill time.
- Measured with this client on 2026-12-24 for `pytest-dev/pytest`: about 1.6 seconds per jobs
  request and 0.3 per commit request (20 of each). At that speed the backfill takes about 65 hours,
  limited by response time and not by the quota. 1.3 has to plan for this.
- Adds `httpx` as a runtime dependency, and `PyYAML` to read the settings file.
- Revisit if: the project needs many more endpoints or GitHub App authentication in Python
  (githubkit), or sending requests one at a time is slower than the quota allows.
