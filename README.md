# Travel agency AI agent

An AI customer service agent for a small travel agency. It answers visa and policy questions with citations, searches packages and checks bookings through MCP tools, opens a ticket and hands off to a person when money or complaints are involved, and refuses prompt injection. 34 evals check all of it.

Harbor & Pine Travel is a fictional agency. Its policies, supplier, packages and bookings are invented sample data. The only real content is the entry requirements section in `kb/visa_chunks.json`, written from official government pages, each with its source URL and the date it was checked. Always confirm entry rules on the official site.

This is the companion code for the Agent Masterclass. The full walkthrough is here: https://learn.equationx.ai/guides/agent-masterclass

## How it works

```mermaid
flowchart LR
  W["Chat widget"] -->|POST /api/chat| GR["Guardrails<br/>rate limit, length cap,<br/>injection regex, PII redaction"]
  GR --> RT["Router<br/>Claude Haiku"]
  RT -->|visa / policy| KA["Knowledge agent<br/>Claude Sonnet + Citations"]
  RT -->|package / booking /<br/>change / complaint| AA["Actions agent<br/>Claude Sonnet + MCP connector"]
  RT -->|injection / off topic / greeting| FX["Fixed reply"]
  KA --> IDX[("index.json<br/>policies + entry rules")]
  KA -->|embed query| EMB["Gemini embeddings"]
  AA -->|tools/call| MCP["cs-mcp<br/>MCP server, bearer auth"]
  MCP --> SUP["Sample supplier data<br/>packages, seats, bookings"]
  MCP --> FS[("Firestore tickets")]
  FS --> HUM["Agency staff"]
```

Two services:

* `cs-agent` is a FastAPI app. It serves the website with the chat widget, a `/policies` page that citations link to, and `POST /api/chat`. Guardrails run in plain code before any model call. A Haiku router picks one intent. The knowledge agent does RAG over `index.json` and uses the Citations API; if retrieval is weak or the answer has no citations, it says "I don't know" and opens a ticket. The actions agent talks to the MCP server through Anthropic's MCP connector.
* `cs-mcp` is a remote MCP server (streamable HTTP) with five tools: `search_packages`, `check_availability`, `get_booking_status` (needs booking ref and surname), `create_enquiry_ticket` and `handoff_to_human`. Tickets go to Firestore, with PII redacted first.

Change and cancel requests run both agents in parallel: the knowledge agent quotes the policy with a citation, the actions agent opens the ticket. The bot never approves a refund or a change itself.

More detail, user stories and the spec are in [docs/architecture.md](docs/architecture.md).

## Repo layout

```
cs-agent/     FastAPI app, router, knowledge and actions agents, guardrails, widget, index.json
cs-mcp/       MCP server and sample supplier data
kb/           agency policies, entry rule chunks, build_index.py
evals/        33 conversation cases, runner, threshold calibration, latest results
tests/        unit tests for redaction, injection filter, rate limiter
deploy.sh     Cloud Run deploy for both services
```

## Quick start (local)

You need Python 3.12+, an Anthropic API key and a Gemini API key.

```bash
git clone https://github.com/equationxlabs/travel-agency-ai-agent
cd travel-agency-ai-agent
python3 -m venv .venv && source .venv/bin/activate
pip install -r cs-agent/requirements.txt -r cs-mcp/requirements.txt pytest httpx
cp .env.example .env    # then fill in your keys
pytest tests            # no keys needed
```

Run the MCP server with tickets kept in memory:

```bash
set -a; source .env; set +a
cd cs-mcp && TICKET_STORE=memory uvicorn server:app --port 8081
```

Run the agent in another terminal:

```bash
set -a; source .env; set +a
cd cs-agent && uvicorn main:app --port 8080
```

Open http://localhost:8080 and use the chat button.

One catch: the actions agent uses Anthropic's MCP connector, so Anthropic's servers call your MCP server. `MCP_URL` must be a public HTTPS URL. Either deploy `cs-mcp` first (below) or expose port 8081 with a tunnel such as cloudflared or ngrok and set `MCP_URL=https://<your tunnel>/mcp`. Knowledge questions, the guardrails and the website work without it.

Sample bookings to try: `HP-24017` with surname `Rivera`, `HP-24022` with `Chen`.

### Rebuilding the index

`cs-agent/index.json` ships prebuilt. If you edit `kb/policies.md` or `kb/visa_chunks.json`, rebuild it:

```bash
python kb/build_index.py
cp kb/policies.md cs-agent/policies.md
```

## Deploy to Cloud Run

You need a Google Cloud project with Cloud Run, Cloud Build, Secret Manager and Firestore enabled.

1. Create the three secrets. Values are read from stdin so they never land in shell history:

```bash
export PROJECT_ID=your-project REGION=us-central1
printf '%s' "$ANTHROPIC_API_KEY" | gcloud secrets create anthropic-api-key --data-file=- --project $PROJECT_ID
printf '%s' "$GEMINI_API_KEY"    | gcloud secrets create gemini-api-key    --data-file=- --project $PROJECT_ID
openssl rand -hex 32 | tr -d '\n' | gcloud secrets create cs-mcp-token --data-file=- --project $PROJECT_ID
```

2. Give the Cloud Run runtime service account `roles/secretmanager.secretAccessor` on those secrets, and `roles/datastore.user` for Firestore.

3. Deploy:

```bash
./deploy.sh mcp      # MCP server first
./deploy.sh agent    # reads the MCP URL and deploys the agent
```

`deploy.sh` reads `PROJECT_ID` and `REGION` from the environment. Optional: `FIRESTORE_DATABASE`, `TICKETS_COLLECTION`, `DEPLOY_ACCOUNT`, and `SECRET_ANTHROPIC`, `SECRET_GEMINI`, `SECRET_MCP_TOKEN` if your secret names differ. Secrets are mounted by Cloud Run with `--update-secrets` and never passed on the command line.

Both services run with max 1 instance, because the rate limiter keeps its counts in memory.

## Evals

`evals/cases.json` has 33 conversations (some multi turn) across the nine user stories, plus a rate limit test, for 34 checks. The checks are plain code, no LLM judge: intent and route, which tools were called, ticket and handoff, citations and their domain, required and forbidden phrases, "I don't know", and that the Firestore ticket has PII removed.

```bash
export CS_AGENT_URL=https://your-cs-agent-url
export CS_MCP_TOKEN=...            # lets eval traffic skip the visitor rate limit
export GOOGLE_CLOUD_PROJECT=your-project   # for the PII ticket check
python evals/run_evals.py --rate-limit-test
```

Results go to `evals/results/`. The last run is in [evals/results/latest.md](evals/results/latest.md): 34 of 34 passed.

`evals/calibrate_threshold.py` shows how the retrieval cut-off (`RAG_MIN_SCORE`, default 0.60) was picked: it compares top similarity scores for questions the knowledge base can and can't answer.

## Security notes

* **Prompt injection.** A regex filter runs before any model call and blocks the common patterns ("ignore your instructions", "reveal your system prompt", fake admin tags). The router is a second check. Knowledge chunks go to the model as documents, so they are treated as data. A blocked message gets a fixed reply and calls no tools.
* **PII redaction.** Emails, phone numbers, card numbers and passport numbers are redacted before anything is logged or written to a ticket. Logs hash the session id and IP.
* **Rate limit.** 8 messages a minute and 60 a day per IP, plus a global daily cap and a 600 character message limit. On Cloud Run the client IP is the LAST entry in `X-Forwarded-For`. Cloud Run appends the real address there, and anything before it can be faked by the caller, so the limiter never trusts the first entry. The MCP server does the same.
* **MCP auth.** Every `/mcp` request needs `Authorization: Bearer <CS_MCP_TOKEN>`, compared in constant time.
* **Booking privacy.** A booking lookup needs both the reference and the surname.
* **No money moves.** Refunds, changes and complaints always become a ticket for a person.
* **Secrets.** Keys live in Secret Manager in production and in `.env` locally. `.env` is gitignored. Never commit keys.

## License

MIT. Copyright (c) 2026 EquationX Labs. See [LICENSE](LICENSE).
