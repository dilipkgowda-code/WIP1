# WIP local end-to-end prototype

## Start the prototype

From the repository root, open PowerShell and start the prototype:

```powershell
.\start-prototype.ps1
```

The launcher finds an installed Python runtime and starts the API and static-file server together. Keep the PowerShell window open while using the prototype; press `Ctrl+C` to stop it. Open `http://127.0.0.1:8000/application-flow/login.html`. This is the shared entry point for the candidate, hirer, learner, and assessor demo routes. If port 8000 is already in use, set another local port before starting, for example `$env:PORT = "8001"`.

## Main screens

- Candidate application: `http://127.0.0.1:8000/application-flow/candidate-application.html`
- Candidate status lookup: `http://127.0.0.1:8000/application-flow/candidate-tracking.html`
- Hirer ATS dashboard: `http://127.0.0.1:8000/application-flow/ats-dashboard.html`
- Hirer job designer: `http://127.0.0.1:8000/application-flow/hirer-job-designer.html`
- Learner and assessor prototype: routed from the login screen to `wip_learning_portal.html`

All pages and API routes use the same local origin. Do not start a separate static file server for this flow.

## End-to-end demo walkthrough

1. Sign in as **Hirer / Admin** and create an enabled fintech role with screening criteria.
2. Return to sign in as **Candidate**, select that role, complete the form, and attach a fictional PDF, DOC, or DOCX resume.
3. Open **Already applied?** and use the same email address to see the candidate-facing status.
4. Sign in as **Hirer / Admin**, open the ATS pipeline, search or filter the new application, and update its stage, interview details, or result.
5. Return to the candidate status page to see the update. Email delivery is reported in the UI and becomes active only after SMTP settings are configured.
6. Choose **Learner** or **Assessor / Trainer** at sign-in to reach the existing learning prototype.

## Local persistence and email

The server creates `application-flow/data/application-flow.sqlite3` on first start. It stores roles, applicant records, uploaded resumes, and the learning prototype's progress/questions/assignment state. Set `WIP_DATABASE_PATH` to use a different local SQLite file. The database folder and SQLite files are excluded from Git.

To send confirmation and application update emails, copy the repository's `.env.example` to `.env` and fill in the SMTP settings supplied by your email provider. The launcher loads those settings for the server. `.env` is excluded from Git; never commit real credentials. Set `SMTP_USE_SSL=true` for providers that require implicit TLS (commonly port 465); the default uses STARTTLS (commonly port 587). Without SMTP configuration, applications and workflow changes still save, and the API reports email delivery as `not_configured`. Invalid SMTP settings or provider errors are recorded as `failed` and do not interrupt a saved application or ATS update; an authorized hirer can retry from the ATS screen.

## API routes

- `GET /api/health` — server status.
- `GET /api/jobs`, `POST /api/jobs`, `PATCH /api/jobs/{jobId}` — list, create, and update roles and screening criteria; role references are immutable, and `enabled` must be a Boolean.
- `GET /api/applications?q=python%20AND%20(risk%20OR%20payments)&stage=Screening&jobId=FIN-ROLE-001` — search/filter applications with `AND`, `OR`, `NOT`, parentheses, and quoted phrases. Empty and unterminated quoted phrases are rejected.
- `POST /api/applications` — submit an application and resume for an existing enabled role; the server uses the saved role title and rejects disabled or unknown roles. Sends receipt email when SMTP is configured.
- `PATCH /api/applications/{id}` — update stage, interview, or candidate-facing outcome; sends an update email when SMTP is configured.
- `POST /api/applications/{id}/notifications/retry` — retry the confirmation or latest candidate-facing update after SMTP is configured; already-sent notifications cannot be duplicated through this route.
- `GET /api/candidate/applications` — candidate-safe status view using the demo `X-Demo-Email` header.
- `GET /api/ats/stages`, `GET /api/ats/jobs` — ATS stage values and applications grouped by role.
- `GET /api/resumes/{id}` — demo resume download.
- `GET /api/learning/state`, `PUT /api/learning/state` — load/save the learning prototype's state.

## Prototype boundary

The login selects a role; it does not authenticate or authorize users. Candidate status lookup by email is also only a demo convenience. Use fictional data, and do not expose the server to the public internet. SQLite is local prototype storage, not the planned Catalyst production data architecture. Production work still needs real authentication and role authorization, tenant isolation, protected file storage, malware scanning, retention/deletion controls, audit logging, and a monitored email provider. Have the hiring entity's Indian employment counsel review applicant notices and declarations before production use.

