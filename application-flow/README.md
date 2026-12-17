# WIP application flow prototype

Serve the repository root from a local static web server, then open `/application-flow/login.html` to start at the demo sign-in. For example, from the repository root run `python -m http.server 8000` and open `http://localhost:8000/application-flow/login.html`. The role selector routes candidates and hirers to the application flow, and learners and assessors to the existing learning prototype. Serving from one origin lets the application page read enabled roles from the existing `wip.hiring.roles.v1` browser-storage key. The candidate side accepts a demo application and displays application notices. The hirer side supports Boolean skill filtering, stage changes, interview scheduling, and outcomes.

This is a front-end-only local prototype. It stores demo data in browser local storage; there is no server, authentication, email delivery, or production candidate-data protection. Do not use real applicant information. Automated tests were intentionally skipped for this pass.
# Local application-flow backend

The prototype now starts from the role selector. It uses one Python server for the pages and JSON API, and a local SQLite database for role, application, and resume records.

Start the backend from the project folder with:

```powershell
python application-flow/server.py
```

Then open `http://127.0.0.1:8000/application-flow/login.html`.
The expanded candidate form is at `http://127.0.0.1:8000/application-flow/candidate-application.html`.
Candidate status lookup is at `http://127.0.0.1:8000/application-flow/candidate-tracking.html`.
The hirer application pipeline is at `http://127.0.0.1:8000/application-flow/ats-dashboard.html`, and role setup is at `http://127.0.0.1:8000/application-flow/hirer-job-designer.html`.

Set `SMTP_HOST`, `SMTP_PORT`, `SMTP_USER`, `SMTP_PASSWORD`, and `SMTP_FROM` in the shell before starting the server to send confirmation and application-update emails. Keep credentials in environment variables; do not commit them. Without SMTP settings, the workflow still saves data and reports the email status as `not_configured`.

The server hosts the project pages and exposes a small JSON API:

- `GET /api/health` — confirms the server is running.
- `GET /api/learning/state` / `PUT /api/learning/state` — load and save demo learning progress, questions, saved resources, and trainer assignment state.
- `GET /api/applications` — returns the demo application list. To filter by candidate, send `X-Demo-Email: candidate@example.com`.
- `GET /api/candidate/applications` — candidate-safe status view filtered by the demo email header.
- `GET /api/ats/jobs` — group applications by job for the hirer dashboard.
- `GET /api/ats/stages` — list valid application stages.
- `GET /api/jobs` — list roles and their Boolean screening criteria.
- `POST /api/jobs` — create a role.
- `PATCH /api/jobs/{jobId}` — update a role, screening criteria, or enabled state.
- `POST /api/applications` — create an application. Requires `jobId`, `jobTitle`, `candidateName`, `candidateEmail`, and a `resume` object containing `filename` and base64 file data. PDF, DOC, and DOCX are accepted up to 5 MB.
- `GET /api/resumes/{id}` — downloads an uploaded resume in this demo.
- `PATCH /api/applications/{id}` — update `stage`, `interview`, and/or `result`.

This is a local prototype backend. Roles, applications, and resumes are stored in `application-flow/data/application-flow.sqlite3` and survive a server restart. That folder is excluded from Git. The login is role selection, not authentication; the candidate email header is only a demo filter. Use fictional candidate information only and do not expose this server to the internet. A production service needs authenticated roles, tenant isolation, encrypted persistent storage, validation and audit controls, malware scanning, retention/deletion controls, and a monitored notification provider. The sample eligibility and declaration wording is product guidance, not legal advice; have the hiring entity's Indian employment counsel review the wording and applicant privacy notice before production use.

