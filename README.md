# Employee Desk — Leave & Employee Management

A leave and employee management system for a 20–25 person company.

```
React + TypeScript + Tailwind ──► S3 + CloudFront ──(/api/*)──► API Gateway (HTTP API)
                                                                     │
                                          EventBridge Scheduler ──► FastAPI on Lambda (Mangum)
                                                                     │        │         │
                                                             RDS MySQL 8.4  Cognito   Amazon SES
```

CloudFront serves the SPA and also forwards `/api/*` to API Gateway, so the browser talks to one origin and never sends CORS requests in production.

## Features

| Module | What's included |
|---|---|
| **Directory / Org chart** | Profiles (designation, department, manager, joining date, contact), grid/list/team views, search and filters, org chart you can collapse and zoom plus an outline view, and a profile page showing leave balance, history and team (manager, peers, reports) |
| **Leave management** | **Country-specific leave types and policies**: each type applies to chosen countries (or all), so employees only see and accrue their own country's leave. Seeded: India (Annual 18, Casual 8, Sick 10), Israel (Annual 12, Sick 18 accumulating to 90, Reserve Duty), Ukraine (Annual 20, Sick by certificate), and Unpaid for everyone. Full-day and half-day (1st/2nd half) leave. Balances show credited, used, pending and available days. Yearly, quarterly or monthly accrual, pro-rated for new joiners, with carry-forward caps. Per-type rules: notice period, maximum consecutive days, backdating and negative balance. Every application needs a reason of at least 30 characters, and can CC colleagues (company addresses only), who are copied on the application, decision and cancellation emails. Modify or cancel requests |
| **Approval workflow** | Manager approval, manager then HR (two levels), or HR only, configurable separately for leave and WFH. HR/Admin can override any decision and each override is flagged. Pending-approval dashboard. Full history for every request |
| **Holidays & calendar** | **Country-specific holiday calendars** (India, Israel and Ukraine seeded), each with its own holidays and weekend (Israel: Fri–Sat). Employees get a calendar from their country, and HR can override it per person. Optional holidays (employees opt in, up to a set number per year). Weekends, holidays and chosen optional holidays are left out of day counts using each employee's own calendar. The team calendar shows every country's holidays, tagged by country |
| **Employee services** | Work-from-home requests (with a monthly limit). Employees can edit their own profile details |
| **Dashboards** | **My desk** is everyone's home page: today's status, quick actions, balance rings, the next holiday, a 7-day view of who on your team is off or working from home, and birthdays and work anniversaries (day/month only; can be turned off in Settings). Managers also get **My team** (availability, pending approvals, the next 2 weeks of leave), and HR/Admin get **Organization** (headcount, who's out, pending requests, leave by month and by country-specific type, recent activity) |
| **App shell** | A top bar with people/page search (Ctrl+K), **Apply leave** from any page, a notifications bell (requests awaiting you and decisions on your own requests) and an account menu. The sidebar can collapse to icons. Works at phone width |
| **Reports** | Utilization, employee history, department-wise, monthly/yearly. Every report exports to CSV and Excel. Managers only see their own reporting tree |
| **Notifications (SES)** | Emails for applications, decisions, manager→HR escalation, cancellations and WFH, plus scheduled reminders for requests pending too long |
| **Admin** | Employees (creating one also creates their Cognito login), departments, designations, reporting lines (circular reporting is blocked), leave policies, holidays, approval settings, system settings, balance adjustments, audit log |
| **AI Assistant** | A LangGraph agent in the app (**AI Assistant** in the sidebar): answers from live LeaveDesk data and cited HR policies, works out eligibility for dates (holidays, balance, team clashes), asks when a request is ambiguous, and submits, cancels, approves or rejects only after you confirm. See [AI Assistant](#ai-assistant) |

**Roles:** `EMPLOYEE`, `HR`, `ADMIN` are stored on the employee record. **Managers are not a role.** Anyone with active direct reports is treated as a manager automatically.

**Visibility:** Everyone can see the directory and org chart. Leave balances and history are visible only to the employee, their management chain and HR.

## Repository layout

```
backend/            FastAPI app (app/), tests/, requirements*.txt
  app/models.py     SQLAlchemy models (MySQL; SQLite also works for local dev and tests)
  app/services/     balances & accrual, approvals, working-day maths, SES, Cognito, settings
  app/routers/      employees, catalog, leaves, approvals, services (WFH), calendar,
                    dashboard, reports, admin
  app/ai/           AI assistant: LangGraph agent, tools, MCP server, RAG, evaluation suite
  app/seed.py       demo data (22 employees, policies, holidays, sample requests)
  app/bootstrap.py  first-run setup for production (tables + policies + first admin)
frontend/           Vite + React 18 + TypeScript + Tailwind + TanStack Query
infra/template.yaml AWS SAM: Cognito, RDS, Lambda, HTTP API, S3, CloudFront, SES, schedules
scripts/            build / deploy / bootstrap helpers (bash; use Git Bash on Windows)
docs/schema.sql     MySQL DDL (generated: python -m app.db_init --sql)
```

## Run locally

**Backend** (Python 3.12):

```bash
cd backend
python -m venv .venv && source .venv/bin/activate      # Windows: .venv\Scripts\activate
pip install -r requirements-dev.txt
cp .env.example .env              # AUTH_MODE=dev; choose MySQL (docker compose up -d) or SQLite
python -m app.seed --reset        # tables + demo data
uvicorn app.main:app --reload --port 8000   # http://localhost:8000/api/docs
```

**Frontend** (Node 20+):

```bash
cd frontend
npm install
cp .env.example .env.local        # VITE_AUTH_MODE=dev
npm run dev                       # http://localhost:5173 (proxies /api to :8000)
```

In dev auth mode the login screen lists every employee, so you can sign in as anyone. Good accounts to try:
- **Arjun Mehta**: CEO / Admin
- **Priya Sharma**: HR
- **Vikram Singh**: Tech Lead, manages 7 people
- **Rohan Das**: Software Engineer (India)
- **Noam Levi**: Senior Software Engineer (Israel, Fri–Sat weekend)
- **Oleksandr Kovalenko**: UI/UX Designer (Ukraine)

Dev mode trusts an `X-Dev-User` header. **Never** deploy with `AUTH_MODE=dev`.

**Tests:** `cd backend && pytest`. There are 107 tests: 62 for the AI assistant (including its evaluation suite) and 45 end-to-end tests covering the leave reason and CC rules, the dashboards and notifications, country leave policies, country calendars (per-country weekends and holidays, assignment and overrides), the workflow, balances, accrual, carry-forward, overlaps, half-day leave, permissions, reports/exports and jobs.

## Deploy to AWS

Use Terraform when MySQL and SES already exist. It places the Lambda in your private subnets, opens MySQL to that Lambda, and sends mail through the SES identity you already verified. It does not create a database or an SES identity. Steps are in [infra/terraform/README.md](infra/terraform/README.md).

### SAM (creates its own RDS instance and SES identity)

Prerequisites: AWS CLI, SAM CLI, Node 20+, Python 3.12, and a VPC with **two private subnets that have NAT** (the Lambda calls Secrets Manager, SES, SSM and Cognito).

```bash
# 1. Infrastructure + API (first run asks for parameters and saves them to infra/samconfig.toml)
./scripts/deploy-backend.sh --guided        # stack name: leavedesk

# 2. Frontend (reads Cognito IDs and the bucket from stack outputs)
./scripts/deploy-frontend.sh leavedesk

# 3. One-time: create tables, default leave policies, India/Israel/Ukraine holiday calendars
#    and the first Admin (they get an email invite)
./scripts/bootstrap.sh you@company.com "First" "Last" "Your Company" leavedesk
```

Then sign in as that admin and set up departments, designations, holidays and settings. Add employees under **Admin → Employees**. Each new employee gets a Cognito invite email, and reporting lines decide who approves whose leave.

**SES:** the template creates the SES identity, but you still have to verify it: DNS records for a domain, or the confirmation link for a single email address. New AWS accounts are in the SES sandbox, which only delivers to verified addresses. Request production access before go-live.

**Scheduled jobs** (EventBridge Scheduler → same Lambda with `{"job": ...}`):

| Job | When | What |
|---|---|---|
| `accrual` | daily 00:15 | Creates missing balances and credits any monthly/quarterly accrual that is due. Safe to run repeatedly |
| `reminders` | weekdays 09:30 | Emails approvers about requests pending longer than `reminder_after_hours` |
| `year-end` | 1 Jan 00:30 | Recalculates how much unused leave carries forward from last year |

Admins can also run these from **Admin → Settings**.

**Rough cost** (ap-south-1 / us-east-1, 25 users): RDS db.t4g.micro is about $12–15/month. A NAT gateway is about $32/month if you don't already have one. Lambda, API Gateway, CloudFront, S3, Cognito (under 50k MAU) and SES stay within the free tier or cost a few cents.

## Design notes

- **Balances can't drift.** A balance row stores only credits: allocated, accrued, carried forward and adjustments. Used and pending days are always summed from leave requests, so approving, cancelling, modifying or overriding a request never needs balance bookkeeping.
- **Leave policies per country:** `leave_types.country_codes` lists the countries a type applies to (empty means all). An employee's policy country is their `country_code`, or their holiday calendar's country if that's empty. Accrual, balances, applications, adjustments and reports only use the types that apply. If someone moves country, types they already used that year stay visible as "previous policy" but stop accruing.
- **Holiday calendars** (`services/calendars.py`): an employee's calendar is their HR-assigned calendar if set, otherwise the calendar for their `country_code`, otherwise the default calendar. Each calendar can set its own weekend days (falling back to the company setting). Starter holiday data is in `app/holiday_data.py`. **Verify those dates**: Hebrew-calendar, Orthodox and lunar holidays move every year. Under martial law, Ukraine's public holidays are not statutory days off, so keep only the ones your company grants.
- **Day counting** (`services/workdays.py`) uses the employee's calendar: it skips that calendar's weekend days, its mandatory holidays and the employee's chosen optional holidays from that calendar. Two half-day requests for different halves of the same day are allowed.
- **Approval routing** (`services/approvals.py`) is shared by leave and WFH requests. Employees without an active manager go to HR. Nobody can approve their own request, except an Admin (usually the CEO), and you can turn on auto-approval for that case.
- **Audit:** every approval action is written to `request_history` (visible in Approvals → History and on each request). Admin changes go to `audit_logs` with before/after values.
- **Schema:** `Base.metadata.create_all` runs from `bootstrap` and `seed`. Columns added after the first release are created by `app/db_upgrade.py` when the app starts. It's idempotent, and the database user needs `ALTER`. If the schema starts to change often, move to Alembic.

## AI Assistant

The assistant is an agent inside LeaveDesk, not a separate app. The existing API and database remain the source of truth: the agent **never queries the database**. Every fact comes from the existing REST routes, called in-process with the signed-in user's own credentials, so the backend enforces validation, business rules and permissions exactly as it does for the UI.

```
LeaveDesk UI ── AI Assistant page ──► POST /api/v1/ai/chat (SSE)
                                          │
                                   LangGraph agent  ◄── AgentContext (from the authenticated user, never from the model)
               ┌──────────────────────┼─────────────────────────┐
         Claude / rule brain     LeaveDesk tools             Policy RAG           Checkpoints (memory, paused approvals)
                                      │                        │                         │
                          LeaveDesk MCP server ──(fallback)──┐ │                 AI store (SQLite or Postgres,
                                      │                      │ │                  separate from MySQL)
                                      └──► existing REST routes ──► services ──► MySQL
```

### The graph

`app/ai/graph.py`: **context → intent analyzer → request planner → tool selection ⇄ tool execution → result analyzer**, then conditionally **clarify**, **respond**, or **prepare action → human approval (`interrupt`) → execute → verify → respond**.

The planner decides which information an intent needs; a balance question calls only `get_leave_balance`. The analyzer re-plans from what comes back:

- no leave type given → evaluate each candidate leave type;
- paid balance exhausted → also check unpaid leave;
- no policy section found → search once more with a broader query.

It asks the user when something is ambiguous (two matching requests, two people with the same name), and it never loops more than `AI_MAX_TOOL_ROUNDS` times.

Safety is built into the structure, not the prompts:

- **Identity** comes from `AgentContext`, which is built from the authenticated user. Tools accept other people only by name, and LeaveDesk decides whether the caller may see them. A 403 is explained to the user, never worked around.
- **Leave applications follow the same rules as the form**: once the dates check out, the assistant asks for the reason if it is missing or shorter than `LEAVE_REASON_MIN_LENGTH` (30 characters) and stores it in the user's own words. People named for CC ("cc Priya", "keep neha@… in CC", "cc my manager") are looked up in the directory; names it can't match are flagged on the card, never guessed. The card lets the user edit the reason and the CC list (the same `EmailChips` field as the form); LeaveDesk still validates both on submit.
- **Writes** (`create_leave_request`, `cancel_leave_request`, `decide_request`) are never offered to the model. They run only in the `execute_action` node, after the graph resumes from an approval, and each approval id executes at most once. The result is then read back from LeaveDesk (`verify`).
- **Required steps** always run, even if the model skips them. For example, the `calculate_leave_days` dry run happens before any submission.
- **Grounding**: numbers come from tool results, and policy statements come from retrieved sections with the section cited. If a tool still fails after retries, the answer says what couldn't be verified instead of estimating.
- **Trace** events show the node, tool, transport, status, a short result and the duration. They never contain model reasoning.

### Brains

| `AI_BRAIN` | What it does |
|---|---|
| `claude` | Uses Claude (`AI_MODEL`, default `claude-opus-5-5`) through the Anthropic SDK: structured-output intent extraction, strict read-only tool definitions with `tool_choice: auto`, and a streamed, grounded answer. Adaptive thinking with per-step effort (`AI_EFFORT_*`). Server-side refusal fallbacks (`fallbacks: "default"`) are on by default (`AI_LLM_FALLBACKS`). If a Claude call fails, that step falls back to the rule brain and the trace records it |
| `rules` | Deterministic, offline intent rules and templated answers. Used by the evaluation suite, and when no API key is configured |
| `auto` (default) | `claude` when `ANTHROPIC_API_KEY` is set, otherwise `rules` |

### Tools and MCP

`app/ai/tools.py` defines each tool once: a schema plus an implementation that calls an existing endpoint. The read tools are:

- `get_employee_profile`, `search_employees`, `get_team_members`
- `get_leave_balance`, `get_leave_types`, `get_leave_history`, `get_leave_requests`, `get_leave_request`
- `get_holidays`, `get_team_calendar`
- `calculate_leave_days` (→ `POST /leaves/preview`)
- `get_leave_policy` (RAG)
- `get_pending_approvals`, `get_leave_report`, `get_org_overview`

The three write tools are listed above. Transient failures are retried; a `4xx` response is treated as an answer, not retried.

The **LeaveDesk MCP server** (`app/ai/mcp_server.py`) serves the same specs as `employee.get_profile`, `leave.get_balance`, `holiday.get_calendar`, `calendar.get_team_calendar`, `policy.get_policy`, `leave.create_request` and so on.

With `AI_TOOL_TRANSPORT=mcp` (the default), the agent calls tools through MCP: an in-process server over memory streams, or a standalone server at `AI_MCP_URL`. When MCP is unavailable it falls back to direct REST calls. Writes fall back only when the request provably never reached the server.

```bash
python -m app.ai.mcp_server                    # stdio, e.g. for a desktop MCP host (set LEAVEDESK_DEV_USER or LEAVEDESK_TOKEN)
python -m app.ai.mcp_server --transport http   # streamable HTTP on :8765/mcp; forwards Authorization / X-Dev-User
```

Write tools are annotated as not read-only, so MCP hosts ask before calling them.

### HR policies (RAG)

Policy documents are markdown files in `app/ai/policies/`: leave, carry forward, casual, sick, holiday, maternity, paternity, WFH, and the India, Israel and Ukraine HR policies. **These are sample texts; replace them with your approved policies.**

- **Chunking and country filtering**: documents are chunked by numbered section. A section can be limited to certain countries with `<!-- countries: IN -->`, and retrieval returns only the sections for the employee's country.
- **Retrieval** is hybrid: hashed-feature embeddings plus BM25, with an absolute relevance floor, so an unrelated question gets "not found" rather than a loosely matching section.
- **Vector store**: SQLite by default, or **pgvector** with `AI_STORE_URL=postgresql://...`. For pgvector, run `docker compose --profile ai up -d` and `pip install "psycopg[binary]" langgraph-checkpoint-postgres`.
- **Managing documents**: HR and Admin users can add or replace documents under **AI Assistant → Policies**, or with `PUT /api/v1/ai/policies/{id}`. The index rebuilds automatically; `python -m app.ai.rag --reindex` rebuilds it by hand.

### API

| Endpoint | Purpose |
|---|---|
| `POST /api/v1/ai/chat` | Body `{message, conversation_id?}`. Returns server-sent events with `Accept: text/event-stream` (`run`, `trace`, `token`, `message`, `approval`, `done`), JSON otherwise. Typing "yes" or "no" answers a pending approval; any other message drops it |
| `POST /api/v1/ai/chat/{id}/approval` | Body `{action_id, approved, comment?, leave_type?, cc_emails?}` (for leave, `comment` is the reason). Resumes the paused graph |
| `GET/DELETE /api/v1/ai/conversations[/{id}]` | Your own conversations (thread ids are scoped to the employee) |
| `GET /api/v1/ai/policies[/{id}]`, `PUT/DELETE` (HR) | The policy library and source documents |
| `GET /api/v1/ai/admin/runs`, `/admin/metrics` (HR) | Observability: one row per run with intent, tools, errors, fallbacks and latency. No message text is stored |

Setting `LANGSMITH_TRACING=true` with a LangSmith key also sends LangGraph traces to LangSmith.

### Evaluation

```bash
cd backend
python -m app.ai.evals                  # rule brain, throwaway database, 25 cases
python -m app.ai.evals --brain claude   # the same cases against Claude (uses your API key and credits)
python -m app.ai.evals --case ambiguous_date --json report.json
```

The 25 cases cover:

- **Answers**: balance, holidays, eligibility with a holiday in the range, insufficient balance, holiday-only dates, team conflicts, grounded and missing policies
- **The ambiguous "next week" flow**: ask the dates → resolve → ask the reason → approve → create → verify
- **Actions**: create (with the stored reason and CC checked in the database), decline and cancel; the mandatory reason (including a new request typed while it is being asked for); a CC name not in the directory; manager approval and disambiguation
- **Access**: unauthorized balance lookup and unauthorized approval
- **Recovery**: tool failure, flaky tools, MCP failure
- **Context**: follow-up memory, multiple countries, HR overview

Each check is scored under one dimension: tool selection, tool arguments, policy grounding, authorization, human approval, final answer or error handling. Writes are checked against the database, not the agent's own report. The suite also runs under `pytest`.

To demonstrate recovery in the UI (dev auth mode only), set `AI_FAULT_INJECTION=get_leave_balance=error` (or `=flaky`, or `mcp=down`).

### Deploying the assistant

- **Streaming and timeouts**: API Gateway buffers Lambda responses, so events arrive together at the end instead of streaming, and the current 29 s Lambda timeout is short for a multi-step Claude turn. In production, run the API (or just `/api/v1/ai/*`) on a container service, or on a Lambda function URL with response streaming and a longer timeout.
- **Persistence**: the default SQLite AI store lives on local disk. On Lambda, set `AI_STORE_URL=postgresql://...` so conversations and pending approvals survive across instances.
- **Secrets**: provide `ANTHROPIC_API_KEY` from Secrets Manager or SSM rather than as plain environment configuration.
