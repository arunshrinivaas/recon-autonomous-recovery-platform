# RECON Milestone 4.11 — Beginner UX and Reporting Quality Audit

**Audit Type:** Read-Only UX, Beginner Usability & Reporting Quality Audit *(no code changes implemented)*  
**Environments Inspected:**
- RECON Podman Frontend (`http://127.0.0.1:8080/`, Brave Chromium CDP `1280×800` desktop & `375×812` mobile)
- AUREN Podman Storefront (`http://127.0.0.1:3000/`, Brave Chromium CDP `1280×800` desktop)

---

## 1. Visual Evidence (Captured Screenshots)

````carousel
![RECON Sign-In Page](/Users/arun/.gemini/antigravity/brain/5d0b5d22-dc49-4de4-83d4-226be1e4b0a2/ux_02_recon_signin.png)
<!-- slide -->
![RECON Overview Desktop](/Users/arun/.gemini/antigravity/brain/5d0b5d22-dc49-4de4-83d4-226be1e4b0a2/ux_03_recon_overview.png)
<!-- slide -->
![RECON Transactions List](/Users/arun/.gemini/antigravity/brain/5d0b5d22-dc49-4de4-83d4-226be1e4b0a2/ux_04_recon_transactions.png)
<!-- slide -->
![RECON Incident Details — Top](/Users/arun/.gemini/antigravity/brain/5d0b5d22-dc49-4de4-83d4-226be1e4b0a2/ux_05_recon_incident_top.png)
<!-- slide -->
![RECON Incident Details — Mid](/Users/arun/.gemini/antigravity/brain/5d0b5d22-dc49-4de4-83d4-226be1e4b0a2/ux_06_recon_incident_mid.png)
<!-- slide -->
![RECON Settings Page](/Users/arun/.gemini/antigravity/brain/5d0b5d22-dc49-4de4-83d4-226be1e4b0a2/ux_07_recon_settings.png)
<!-- slide -->
![RECON Mobile Overview (375x812)](/Users/arun/.gemini/antigravity/brain/5d0b5d22-dc49-4de4-83d4-226be1e4b0a2/ux_08_recon_mobile_overview.png)
<!-- slide -->
![AUREN Storefront Home](/Users/arun/.gemini/antigravity/brain/5d0b5d22-dc49-4de4-83d4-226be1e4b0a2/ux_01_auren_home.png)
````

---

## 2. Screen-by-Screen Beginner UX Evaluation

| Screen | Beginner Clarity | Most Important Info Visible? | Next Action Obvious? | Key Issues Observed |
| :--- | :--- | :--- | :--- | :--- |
| **Login** (`ux_02_recon_signin.png`) | Good | Yes | Yes (`Sign in`) | Copy says `"Authenticate with your FastAPI backend credentials"` (unnecessary backend framework jargon). |
| **Overview / Dashboard** (`ux_03_recon_overview.png`, `ux_08_recon_mobile_overview.png`) | Moderate | Partially | Partially (`Review ↗`) | Top-right hero has `SYNTHETIC: DEVELOPMENT (10k)` + `Generate Synthetic` + `Reset`, which competes with `"Your transactions. Under control."` and dominates mobile above-the-fold. Health strip exposes `MCP STDIO`, `nvidia/nemotron-3-ultra-550b-a55b:free (CLOSED)`. |
| **Transactions** (`ux_04_recon_transactions.png`) | Good | Yes | Yes (`Review ↗`) | `ORDER` (`CONFIRM...`) and `ISSUE TYPE` (`ORDER CREATION FAIL...`) truncate on `1280px` desktop. No explicit "Incidents" nav label. |
| **Incident Details & Report** (`ux_05_recon_incident_top.png`, `ux_06_recon_incident_mid.png`) | Moderate | Buried below `Verification Summary` | Yes (after scrolling) | `Verification Summary` sits above `Incident Briefing`; `EvidencePanel` duplicates `IncidentBriefing`; raw 3-cell `Approval/Execution/Verification` strip duplicates `RecoveryProgression`; `Specialist Agent Activity` (`database_investigator`, `RAG=KEYWORD_ONLY`) is expanded inline instead of tucked into a collapsible technical evidence drawer. |
| **Recovery Activity** | Good | Yes | Yes | Clean filter tabs and audit table. |
| **Settings** (`ux_07_recon_settings.png`) | Moderate | Yes | Yes | Displays hardcoded `"Configured API Base URL: /api (Vite proxy → http://127.0.0.1:8000)"`, which is inaccurate under Podman Nginx (`8080`). |
| **AUREN Storefront** (`ux_01_auren_home.png`) | Good | Yes | Yes | Banner below hero shows `"Live catalogue data is currently unavailable. Ensure the AUREN commerce backend is running to browse products."` during SSR fetch. |

---

## 3. Classified Findings

### Critical
- None. Core authentication, RBAC, CSRF, approval gating, and independent verification are intact and zero JS console errors or mobile overflows (`mobile_overflow: false`) were observed.

### High
1. **`UX-411-H1` — Developer/Demo Data Controls Prominent on Primary Operator Dashboard**: `OverviewPage` places `SYNTHETIC: DEVELOPMENT (10k)`, `Generate Synthetic`, and `Reset` in the hero header (`ux_03_recon_overview.png`, `ux_08_recon_mobile_overview.png`). A beginner operator can accidentally click `Reset` or mistake simulation controls for production operations.
2. **`UX-411-H2` — Incident Report Hierarchy & Duplicated/Technical Sections**: On `TransactionDetailsPage`, `Verification Summary` precedes `Incident Briefing`, `EvidencePanel` duplicates `IncidentBriefing`, the 3-cell `Approval / Execution / Verification` strip duplicates `RecoveryProgression`, and `Specialist Agent Activity` (`database_investigator`, `RAG=KEYWORD_ONLY (0 citation(s))`) + `Retrieved Operational Knowledge` are expanded inline rather than collapsed under a secondary `"Technical evidence & diagnostics"` section.
3. **`UX-411-H3` — Unexplained Technical Jargon on Overview Health Strip**: `AI PROVIDER (OPENROUTER) · MCP STDIO` and `DETERMINISTIC_FALLBACK · nvidia/nemotron-3-ultra-550b-a55b:free (CLOSED)` are opaque to non-technical operators.

### Medium
4. **`UX-411-M1` — Table Column Truncation on `TransactionsPage` & `OverviewPage`**: `CONFIRM...` (`Order`) and `ORDER CREATION FAIL...` (`Issue type`) truncate at `1280px`.
5. **`UX-411-M2` — Hardcoded Vite Proxy Label in `SettingsPage`**: Shows `Vite proxy → http://127.0.0.1:8000` even when served by Podman Nginx.
6. **`UX-411-M3` — Technical Copy on `SignInPage`**: References `"FastAPI backend credentials"`.
7. **`UX-411-M4` — AUREN SSR Catalogue Unavailable Banner**: `ux_01_auren_home.png` displays `"Live catalogue data is currently unavailable"` on initial load.

### Low
8. **`UX-411-L1` — Navigation Clarity for Incidents**: Beginners looking for "Incidents" must infer that incidents live under `Transactions` or `Overview -> Requires attention`.

---

## 4. Recommended Minimum Changes (Pending Review)

1. **Move `Generate Synthetic` / `Reset` out of `OverviewPage` hero** into `SettingsPage` (or a collapsed `"Simulation controls"` drawer) so `OverviewPage` opens directly with `"How RECON works"`, plain-English system health, and `"Requires attention"`.
2. **Reorder & declutter `TransactionDetailsPage` into a concise 8-point Primary Report + Collapsed Technical Drawer**:
   - Primary view: Header (reference, amount, status, timestamps) → `IncidentBriefing` (what happened, business impact, confirmed facts vs. hypothesis) → `RecoveryProgression` (8-stage stepper, recommended/executed action, approval & independent verification outcome) → `ApprovalPanel` (when awaiting approval).
   - Move `VerificationSummary`, `EvidencePanel`, `Specialist Agent Activity`, `Retrieved Operational Knowledge`, and raw `RecoveryPlan` metadata into a single collapsed `"Technical evidence & agent diagnostics"` accordion; remove the redundant 3-cell `Approval/Execution/Verification` strip.
3. **Translate health strip labels to plain English** (e.g., `AI Analysis: Rule-based (Deterministic)` instead of `MCP STDIO · nvidia/nemotron-3-ultra-550b-a55b:free (CLOSED)`).
4. **Fix `TransactionsPage` column widths** (`Order` / `Issue type`), remove `"FastAPI"` from `SignInPage`, and replace the hardcoded Vite proxy string in `SettingsPage`.
5. **Verify AUREN `frontend` SSR `BACKEND_URL`** (`http://auren-backend:8000`) connectivity so the storefront catalogue renders on SSR.
