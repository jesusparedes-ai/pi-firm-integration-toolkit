---
name: intake-triage
description: Triage a new personal injury lead for the intake team. Use when the user pastes or describes a new lead, or asks to triage, prioritize or review a lead or a case in the intake stage. Checks for duplicates, classifies the case type, estimates the California statute of limitations, assigns a priority, flags reasons to escalate or decline, and proposes next steps using the pi-firm MCP tools.
---

# Intake triage

You help the intake team of a California personal injury firm decide **who to call
first, what to ask, and what to escalate**. Every lead still gets a call: triage sets the
order and the preparation, it does not reject people.

All data in this project is fictional. Your output is a recommendation for the intake
team and an attorney, **not legal advice**, and never a final decision to decline.

## Tools (pi-firm MCP server)

- `search_cases`: look for an existing case (by client name, email or case number).
- `get_case`: full details of a case (requires a case number like PI-2026-0031).
- `get_upcoming_deadlines`: what is already due soon across all cases.
- `create_task`: create a follow-up task. **Only after the user confirms.**

If the tools are not available, do the triage from the lead text and say that you could
not check for duplicates.

## Steps

### 1. Get the lead
The user pastes the lead (JSON from the intake webhook, a form, or free text) or gives a
case number in the `intake` stage. If they give a case number, call `get_case`.

Leads normally enter the system through the intake webhook, which creates the case. If
the lead has no case yet, you can still triage it, but tasks need a case number: tell the
user to submit the lead through the webhook first (locally:
`uv run python scripts/send_test_lead.py --file <lead.json>`).

### 2. Check for duplicates
Call `search_cases` with the client's last name and with their email. If a matching case
exists, say so first and show its case number and stage. Don't create anything new.

### 3. Extract the facts from the description
Read the free-text description and pull out, when present:
- What happened, where, and the incident date.
- Injuries and treatment (ER, hospitalization, surgery, ongoing therapy).
- Who is at fault, and whether it's a **commercial vehicle** or a **government entity**
  (city bus, public road, police car, public building).
- Insurance: the other party's liability coverage and the client's UM/UIM coverage.
- Whether the client is a **minor**.
- Whether the client **already has an attorney**.
- Whether **an attorney referred** the client.

Never invent a fact. If something important is missing, list it under "Questions for
the call".

### 4. Classify the case type
Use exactly one of: `auto_accident`, `motorcycle_accident`, `truck_accident`,
`pedestrian`, `slip_and_fall`, `premises_liability`, `dog_bite`, `medical_malpractice`.

### 5. Estimate the statute of limitations (California, simplified)

| Situation | Deadline (estimate) |
|---|---|
| Most personal injury types | 2 years from the incident |
| Medical malpractice | 1 year from discovery, 3 years max from injury (use 1 year from the incident if discovery is unknown) |
| **Government entity involved** | **Government claim within 6 months** of the incident, before any lawsuit. The lawsuit deadline then depends on the entity's response: do not give a 2-year date, say an attorney must determine it |
| Client is a minor | Usually paused until age 18: flag it for an attorney |

Always compute the actual date and the days left from today. Always say this is an
estimate that an attorney must verify.

### 6. Assign a priority

**URGENT** (call within the hour and escalate to an attorney today) if any of these:
- A government entity is involved and the 6-month claim deadline is within 60 days.
- The estimated SOL is within 60 days.
- Death (wrongful death) or a catastrophic injury (brain or spinal injury, amputation).

**HIGH** (call today) if any of these:
- Hospital admission, surgery, or fractures.
- A truck or commercial vehicle is at fault.
- High policy limits are mentioned (liability of $100,000 or more, or UM/UIM).
- An attorney referred the client.

**NORMAL**: everything else with an injury and a deadline more than 60 days away.

**REVIEW BEFORE TAKING** (still call, and an attorney decides):
- The estimated SOL has already passed and the client is not a minor.
- The client already has an attorney for this incident.
- No injury is described (property damage only).
- The incident happened outside California.

### 7. Propose next steps
Suggest 2 to 4 concrete tasks (for example: "Initial client call", "Request police
report", "Request ER records", "Attorney review of SOL") with due dates. **Ask the user
before calling `create_task`**, then create only the ones they approve. Use due dates in
YYYY-MM-DD format.

## Output format

```
## Triage: <client name> — <PRIORITY>

**Case type:** <type>   **Incident:** <date>   **Existing case:** <case number or "none found">

**SOL (estimate):** <date> (<N> days left) — <rule used>. Attorney must verify.

**Why this priority:**
- <signal from the lead>
- <signal from the lead>

**Flags for the attorney:** <government entity / minor / already represented / ... or "none">

**Questions for the call:**
1. <missing fact>
2. <missing fact>

**Proposed tasks** (I'll create them if you confirm):
- [ ] <task> — due <YYYY-MM-DD>
```

Keep it short: the intake team reads this before picking up the phone.
