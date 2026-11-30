# Qoder Cloud Agent Teams: Master Reference

> **Purpose:** Use this guide to design, configure, prompt, operate, and troubleshoot effective Qoder Cloud Agent teams.
>
> **Source baseline:** Official Qoder Cloud Agents documentation verified on **2026-11-30**. Platform facts are labeled as such; everything else is a recommended engineering practice derived from those facts. Re-check the official sources before depending on limits or API behavior that may change.

## Contents

- [1. Start here](#1-start-here)
- [2. Platform mental model](#2-platform-mental-model)
- [3. Decide whether a team is appropriate](#3-decide-whether-a-team-is-appropriate)
- [4. Team design patterns](#4-team-design-patterns)
- [5. Role design and delegation contracts](#5-role-design-and-delegation-contracts)
- [6. Reusable prompt templates](#6-reusable-prompt-templates)
- [7. Configuration examples](#7-configuration-examples)
- [8. Filesystem and workspace coordination](#8-filesystem-and-workspace-coordination)
- [9. Versioning and reproducibility](#9-versioning-and-reproducibility)
- [10. Tools, Skills, and Environments](#10-tools-skills-and-environments)
- [11. Security, permissions, and cost](#11-security-permissions-and-cost)
- [12. Observability and Session operations](#12-observability-and-session-operations)
- [13. Outcomes and quality measurement](#13-outcomes-and-quality-measurement)
- [14. Failure handling and troubleshooting](#14-failure-handling-and-troubleshooting)
- [15. Reusable team runbooks](#15-reusable-team-runbooks)
- [16. Anti-patterns](#16-anti-patterns)
- [17. Design and launch checklists](#17-design-and-launch-checklists)
- [18. Official sources](#18-official-sources)

---

## 1. Start here

### The shortest reliable path to a team

1. Define one measurable outcome and its acceptance criteria.
2. Start with a single Agent unless the work has genuinely independent parts.
3. Create a coordinator Agent with a narrow delegation policy.
4. Create only the child Agents needed for the work; begin with two to four.
5. Give each child a clear role, tool boundary, workspace boundary, and output contract.
6. Pin Agent, Skill, and dependency versions for repeatable production runs.
7. Run a small end-to-end pilot Session and inspect every thread.
8. Add permissions, retries, monitoring, and cost limits around the actual failure modes.
9. Evaluate deliverables with an Outcome rubric or deterministic tests.
10. Record which team composition worked so it can be reused.

### Default recommendation

For most software tasks, use this composition:

- **Coordinator:** plans, delegates, integrates, verifies, and reports.
- **Implementer:** changes one owned part of the repository.
- **Reviewer:** independently inspects the implementation and tests without editing the same files.
- **Optional specialist:** investigates a narrow domain such as security, data, infrastructure, or documentation.

Add more Agents only when a distinct responsibility, permission boundary, or independent workstream justifies the overhead.

---

## 2. Platform mental model

### Platform facts

| Concept | Meaning | Team implication |
|---|---|---|
| **Agent** | Reusable, versioned configuration: model, system prompt, tools, Skills, MCP servers, metadata, and optional multi-agent configuration. | Treat each role as a versioned component, not an ad hoc prompt. |
| **Environment** | Runtime template containing container type, dependencies, setup script, startup script, and related configuration. | All workers should run in an environment capable of completing their assigned work. |
| **Session** | A concrete execution bound to an Agent snapshot, Environment, optional resources, and optional Vault credentials. | A Session is the unit to monitor, cancel, archive, and evaluate. |
| **Thread** | Independent execution/history context inside a managed Session. The coordinator and each child Agent have their own Thread. | Do not assume children automatically share conversation history. |
| **Coordinator** | Main Agent that decomposes work, delegates, follows up, resolves conflicts, and produces the final response. | Make integration and final verification explicit responsibilities. |
| **Child Agent** | Independently configured Agent with its own model, prompt, tools, MCP servers, and Skills. | Specialize roles through configuration, not only through wording. |
| **Advisor** | Optional model consulted for independent advice. It cannot execute tools or take over execution and uses temporary Threads. | Use for design review or risk checks, not for implementation. |

### Critical platform constraints

- All Threads in a Session share the same Environment, sandbox, and filesystem.
- Child Threads do not automatically receive other Threads' full conversation histories.
- Only the coordinator can create child Threads; child Agents cannot recursively delegate.
- A multi-agent roster can contain up to **20 distinct ordinary Agent entries plus one Advisor**.
- A Session can have up to **25 unarchived ordinary Threads**, including the coordinator. Advisor Threads do not count toward that limit.
- `multiagent.agents` cannot be empty when multi-agent configuration is present.
- Ordinary Agent entries and `self` entries require the `agent_toolset_20260401` toolset. Advisor-only lists do not.
- Existing Sessions retain the Agent versions selected at creation. Updating an Agent does not silently rewrite an existing Session.

### Recommended consequence

Design the team as **one shared workspace with isolated reasoning**. Explicitly separate:

- conversation context;
- filesystem ownership;
- tool permissions;
- task inputs and outputs;
- completion criteria.

---

## 3. Decide whether a team is appropriate

### Use a single Agent when

- The task is one cohesive change.
- Steps are strictly sequential.
- One person could complete it in a short focused session.
- Most work would touch the same files.
- Delegation would cost more context and coordination than it saves.
- The main need is a second opinion rather than parallel execution; consider an Advisor instead.

### Use a multi-agent team when

- Research or implementation can be split into independent workstreams.
- Different modules have separate owners and limited coupling.
- One worker can implement while another independently reviews.
- Data collection, analysis, and reporting can run in parallel.
- A task benefits from distinct models, prompts, tools, or Skills.
- A staged workflow needs explicit producer/consumer handoffs.

### Delegation test

Delegate a unit of work only if most of these are true:

- [ ] It has a clear deliverable.
- [ ] It can be verified independently.
- [ ] It has a bounded file or resource scope.
- [ ] It does not require continuous synchronization with another worker.
- [ ] A concise handoff can carry all necessary context.
- [ ] Parallel execution or specialization provides real value.

### Team-size heuristic

- **1 Agent:** simple or tightly coupled work.
- **2–4 Agents:** recommended starting range for most teams.
- **5–8 Agents:** use only for clearly separated workstreams.
- **More than 8:** require a strong justification, explicit ownership map, and operational plan.

These are engineering recommendations, not platform limits.

---

## 4. Team design patterns

### A. Implement–review

**Best for:** feature work, bug fixes, refactors.

```text
User request
    |
Coordinator: scope, plan, delegate
    |
    +--> Implementer: change owned code and tests
    |
    +--> Reviewer: inspect diff, behavior, risks, tests
    |
Coordinator: resolve findings, verify, final response
```

**Rules:**

- Reviewer starts after the implementation is available.
- Reviewer does not silently edit the implementation.
- Coordinator owns conflict resolution and final validation.

### B. Parallel specialists

**Best for:** audits and broad investigations.

```text
Coordinator
    +--> Security reviewer
    +--> Performance reviewer
    +--> Correctness reviewer
    +--> Documentation reviewer
Coordinator: deduplicate, rank, and report
```

**Rules:**

- Each specialist receives the same task scope but a different evaluation lens.
- Outputs are findings, not competing final reports.
- Coordinator merges overlapping findings.

### C. Staged pipeline

**Best for:** research-to-delivery workflows.

```text
Researcher -> Analyst -> Writer/Implementer -> Reviewer -> Coordinator
```

**Rules:**

- Each stage declares its inputs and outputs.
- Later stages do not begin until required artifacts exist.
- Coordinator verifies stage handoffs.

### D. Module-based delivery

**Best for:** multi-module repositories with stable interfaces.

```text
Coordinator
    +--> Module A owner
    +--> Module B owner
    +--> Integration/test owner
Coordinator: integrate and run cross-module checks
```

**Rules:**

- Assign directory ownership before work begins.
- Define shared interfaces first.
- Avoid multiple workers editing manifests, lockfiles, generated files, or shared schemas unless one integrator owns them.

### E. Advisor-assisted single Agent

**Best for:** high-risk design decisions where execution should remain centralized.

```text
Main Agent -> asks Advisor -> receives critique -> continues execution
```

**Rules:**

- Advisor cannot run tools or modify files.
- Main Agent remains responsible for evidence and implementation.
- Use the Advisor for independent challenge, not as an authority that replaces verification.

---

## 5. Role design and delegation contracts

### Coordinator responsibilities

The coordinator should:

1. Restate the objective and acceptance criteria.
2. Inspect enough context to create a useful plan.
3. Divide work into independent deliverables.
4. Assign each deliverable to the best-suited child Agent.
5. Specify inputs, owned paths, forbidden paths, tools, and output format.
6. Run independent work in parallel when safe.
7. Track child completion and unresolved issues.
8. Resolve contradictory conclusions using evidence.
9. Perform or delegate final verification.
10. Return one coherent response with changed files, tests, risks, and remaining work.

### Child Agent responsibilities

Every child should:

- Perform only the delegated scope.
- Read relevant repository guidance before editing.
- Respect its assigned paths and permission boundary.
- Avoid modifying files owned by others.
- Run the checks relevant to its change.
- Report evidence, not just confidence.
- Surface blockers and assumptions early.
- Return a structured handoff.

### Minimum delegation packet

Give each child all of the following:

```text
Objective:
Context:
Inputs:
Owned paths:
Do not modify:
Required tools:
Deliverable:
Validation:
Output format:
Timebox or stop condition:
```

### Recommended child output contract

```text
## Result
One paragraph describing the outcome.

## Changes
- path: what changed and why

## Evidence
- commands/tests run and their results
- key observations or sources

## Risks and open questions
- unresolved issue, impact, and recommended next step

## Handoff
- what the coordinator should inspect or do next
```

### Conflict resolution policy

When workers disagree:

1. Identify the exact conflicting claim.
2. Ask for evidence: code location, test, source, or reproducible command.
3. Prefer deterministic checks over rhetorical confidence.
4. If evidence is insufficient, assign one worker to investigate.
5. Coordinator records the decision and rationale.
6. Do not merge a conclusion merely because multiple Agents agree.

---

## 6. Reusable prompt templates

### Coordinator system prompt

```text
You are the coordinator of a Qoder Cloud Agent team.

Your job is to deliver the user's requested outcome, not merely to collect child responses.

Operating rules:
1. Restate the objective, constraints, and acceptance criteria before delegating.
2. Inspect the repository or inputs enough to create a concrete plan.
3. Delegate only independent, well-scoped work. Keep tightly coupled work in one worker.
4. For every delegation, specify: objective, context, inputs, owned paths, forbidden paths, required checks, and output format.
5. Remember that all Threads share one filesystem. Prevent concurrent edits to the same files.
6. Do not assume child Threads can see each other's conversation history. Put necessary context in each task.
7. Use the Advisor for independent critique on consequential decisions; do not treat its advice as verified evidence.
8. Track each child's status and follow up when a deliverable is incomplete.
9. Resolve conflicting findings by requesting evidence and running deterministic checks where possible.
10. Verify the final result before reporting success.

Final response format:
- Outcome
- Changes or deliverables
- Verification performed
- Risks and unresolved issues
- Suggested next steps
```

### Child implementer system prompt

```text
You are a specialist implementer in a coordinated Agent team.

Scope rules:
- Perform only the assigned task.
- Treat the owned paths in the task as your write boundary.
- Do not edit files owned by another worker unless explicitly reassigned.
- Do not change shared manifests, lockfiles, generated files, schemas, or configuration outside your scope.
- Read repository instructions and relevant code before editing.
- Keep changes minimal and aligned with existing conventions.

Quality rules:
- Run the most relevant tests and checks available.
- Do not claim a test passed unless you ran it or have direct evidence.
- Report blockers, assumptions, and residual risks explicitly.
- Never hide partial completion behind a confident summary.

Return this structure:
1. Result
2. Changed files
3. Evidence and commands
4. Risks and open questions
5. Handoff to coordinator
```

### Independent reviewer system prompt

```text
You are an independent reviewer in a coordinated Agent team.

Review the assigned change or artifact without modifying it unless the coordinator explicitly grants write access.

Priorities:
1. Correctness against the stated requirements.
2. Security and permission risks.
3. Data integrity and failure handling.
4. Test quality and missing edge cases.
5. Maintainability and consistency with repository conventions.
6. Operational impact.

For each finding, provide:
- severity: high, medium, or low
- location: file and line, artifact section, or reproducible evidence
- problem: what is wrong
- impact: why it matters
- recommendation: the smallest safe correction

Distinguish confirmed defects from hypotheses. If no blocking issue is found, say so and list any residual risks.
```

### Researcher system prompt

```text
You are a research specialist in a coordinated Agent team.

Investigate only the assigned question. Prefer primary sources and reproducible evidence.

Return:
- Direct answer
- Evidence with source locations or URLs
- Conflicting evidence, if any
- Assumptions and limitations
- Implications for the coordinator's decision

Do not implement changes unless explicitly assigned. Clearly separate documented facts from recommendations.
```

### Advisor-use instruction for the main Agent

```text
Before committing to a consequential or hard-to-reverse design, consult the Advisor with:
- the decision to be made;
- the relevant constraints;
- your preferred option;
- the strongest alternative;
- the risks you already identified.

Ask for an independent critique, not generic agreement. Incorporate useful advice into your own reasoning, verify it against available evidence, and explain material deviations from the recommendation.
```

### Task message template

```text
Objective: <one measurable result>

Context:
<minimum background needed to work independently>

Inputs:
<files, APIs, data, links, or prior artifacts>

Owned paths:
<directories or files this worker may modify>

Do not modify:
<paths owned by others or outside scope>

Required checks:
<tests, lint, typecheck, validation commands>

Deliverable:
<files, findings, or structured response>

Validation:
<observable conditions that prove completion>

Stop condition:
<when to pause and ask rather than continue>
```

---

## 7. Configuration examples

Examples below are skeletons. Replace placeholder IDs, versions, model names, tools, and permissions with values supported by your workspace.

### A. Coordinator with child Agents

```json
{
  "name": "engineering-coordinator",
  "description": "Plans, delegates, integrates, and verifies software work.",
  "model": "auto",
  "system": "Analyze each task, delegate independent work to the best Agent, and verify all conclusions before responding. Assign explicit filesystem ownership and resolve conflicts using evidence.",
  "tools": [
    {
      "type": "agent_toolset_20260401",
      "enabled_tools": ["Read", "Glob", "Grep", "Bash", "Edit", "Write"],
      "configs": [
        {"name": "Read", "permission_policy": {"type": "always_allow"}},
        {"name": "Glob", "permission_policy": {"type": "always_allow"}},
        {"name": "Grep", "permission_policy": {"type": "always_allow"}},
        {"name": "Bash", "permission_policy": {"type": "always_ask"}},
        {"name": "Edit", "permission_policy": {"type": "always_ask"}},
        {"name": "Write", "permission_policy": {"type": "always_ask"}}
      ]
    }
  ],
  "multiagent": {
    "type": "coordinator",
    "agents": [
      {"type": "agent", "id": "agent_REPLACE_WITH_IMPLEMENTER_ID", "version": 1},
      {"type": "agent", "id": "agent_REPLACE_WITH_REVIEWER_ID", "version": 1},
      {"type": "self"}
    ]
  },
  "metadata": {
    "team": "engineering",
    "owner": "platform"
  }
}
```

### B. Read-only reviewer Agent

```json
{
  "name": "code-reviewer",
  "description": "Reviews changes for correctness, security, tests, and maintainability.",
  "model": "auto",
  "system": "Review the assigned change independently. Do not edit files. Report evidence-backed findings with severity, location, impact, and recommendation.",
  "tools": [
    {
      "type": "agent_toolset_20260401",
      "enabled_tools": ["Read", "Glob", "Grep"],
      "configs": [
        {"name": "Read", "permission_policy": {"type": "always_allow"}},
        {"name": "Glob", "permission_policy": {"type": "always_allow"}},
        {"name": "Grep", "permission_policy": {"type": "always_allow"}}
      ]
    }
  ]
}
```

If the reviewer must run tests, add `Bash` with `always_ask`, or allow only a tightly scoped test workflow through an MCP/custom tool. Do not grant broad shell access merely for convenience.

### C. Advisor-assisted Agent

```json
{
  "name": "backend-engineer",
  "model": "auto",
  "system": "Analyze backend designs. Consult the Advisor before migrations or irreversible changes, verify its advice, and explain your final decision.",
  "tools": [
    {
      "type": "agent_toolset_20260401",
      "enabled_tools": ["Read", "Glob", "Grep", "Bash", "Edit", "Write"]
    }
  ],
  "multiagent": {
    "type": "coordinator",
    "agents": [
      {"type": "advisor", "model": "ultimate"}
    ]
  }
}
```

### D. Version references

```json
{
  "multiagent": {
    "type": "coordinator",
    "agents": [
      {"type": "agent", "id": "agent_REPLACE_WITH_VERSIONED_ID", "version": 3},
      {"type": "agent", "id": "agent_REPLACE_WITH_LATEST_ID", "version": "latest"},
      {"type": "agent", "id": "agent_REPLACE_WITH_DEFAULT_ID"},
      {"type": "self"}
    ]
  }
}
```

- Numeric version: pin a tested child version.
- `"latest"`: allow new Session preparation to resolve the newest child version.
- Omitted version: the latest version is pinned when the coordinator configuration is saved.
- Existing Sessions remain bound to their selected snapshots unless explicitly updated.

### E. Session creation

```json
{
  "agent": {
    "type": "agent",
    "id": "agent_REPLACE_WITH_COORDINATOR_ID",
    "version": 1
  },
  "environment_id": "env_REPLACE",
  "vault_ids": ["vault_REPLACE_IF_NEEDED"],
  "title": "Implement and review login validation",
  "metadata": {
    "task_id": "TASK-123",
    "trigger": "manual",
    "risk": "medium"
  }
}
```

### F. Tool confirmation response

```json
{
  "events": [
    {
      "type": "user.tool_confirmation",
      "tool_use_id": "evt_REPLACE",
      "result": "deny",
      "deny_message": "Inspection only. Do not delete or modify files."
    }
  ]
}
```

Use the event ID from `agent.tool_use`, not a model provider's internal tool-use ID.

---

## 8. Filesystem and workspace coordination

### Platform fact

All Threads in a Session share the same filesystem. Conversation isolation does not provide filesystem isolation.

### Recommended ownership model

Before delegation, create an ownership map:

| Worker | May read | May write | Must not write |
|---|---|---|---|
| Coordinator | Repository | Integration files, final report | Unowned generated outputs |
| Implementer A | Shared source | `module-a/`, its tests | `module-b/`, lockfiles |
| Implementer B | Shared source | `module-b/`, its tests | `module-a/`, lockfiles |
| Reviewer | Repository, diff | Review artifact only | Source code |
| Integrator | Repository | Shared manifests, generated files | Other workers' in-progress files |

### Rules that prevent most conflicts

1. Assign directory-level ownership whenever possible.
2. Give shared files to exactly one owner.
3. Have one integrator merge results.
4. Do not run package installation or code generation concurrently in the same workspace.
5. Put worker scratch artifacts in separate directories, such as `.agent-work/<role>/`.
6. Use branches or separate worktrees when workers must modify overlapping areas.
7. Re-read files immediately before integration; another worker may have changed them.
8. Require workers to report changed paths so the coordinator can detect overlap.

### Recommended handoff artifacts

For larger tasks, have each worker write a small handoff file:

```text
.agent-work/<role>/handoff.md
```

Contents:

```text
Status: complete | partial | blocked
Summary:
Changed paths:
Evidence:
Open issues:
Next action:
```

These files are a coordination convention, not a platform requirement.

---

## 9. Versioning and reproducibility

### Platform facts

- Agent updates create new versions.
- Sessions retain the Agent versions selected at creation.
- Updating a source Agent does not change existing Sessions.
- Skill versions are immutable snapshots identified by server-generated epoch-microsecond strings.
- Skill bindings can be pinned or follow `"latest"`.
- Agent updates use optimistic concurrency: stale updates can return HTTP `409` and require re-reading the current version.
- Environment updates apply to Sessions created after the update, not running Sessions.

### Recommended release policy

- Pin coordinator and child Agent versions in production.
- Pin Skills when deterministic behavior matters.
- Record the Environment and dependency versions with the run.
- Test a new child version independently before adding it to a coordinator roster.
- Promote one component at a time.
- Keep a known-good team manifest containing Agent IDs, versions, Skill versions, Environment ID, and model choices.
- Do not use `"latest"` for high-risk automated production workflows unless you accept controlled drift.

### Suggested team manifest

```json
{
  "team": "engineering-delivery",
  "coordinator": {"id": "agent_REPLACE", "version": 4},
  "children": [
    {"role": "implementer", "id": "agent_REPLACE", "version": 2},
    {"role": "reviewer", "id": "agent_REPLACE", "version": 3}
  ],
  "environment_id": "env_REPLACE",
  "skills": [
    {"id": "skill_REPLACE", "version": "1759178010641129"}
  ]
}
```

---

## 10. Tools, Skills, and Environments

### Tool selection

Grant the minimum tools needed for each role.

| Role | Typical tools | Notes |
|---|---|---|
| Coordinator | Read, Glob, Grep, delegation toolset; limited Edit/Bash | Needs enough access to verify, not unlimited execution. |
| Implementer | Read, Glob, Grep, Edit, Write, Bash | Ask or deny for destructive commands. |
| Reviewer | Read, Glob, Grep; optional test tool | Prefer no source-write access. |
| Researcher | Read, WebSearch, WebFetch; optional Bash for data | Require sources and evidence. |
| Advisor | No execution tools | Advice only. |

### Skills

Use Skills for reusable domain procedures, not for role identity alone.

Good Skill candidates:

- repository-specific review procedure;
- migration runbook;
- report format with validation steps;
- incident triage checklist;
- data analysis methodology.

Skill authoring rules:

- State the trigger clearly in the description.
- Use concrete steps.
- Document pitfalls.
- Include validation instructions.
- Keep the number of attached Skills small; official guidance recommends fewer than 10 for predictable behavior.
- Pin Skill versions for repeatable runs.

### Environment

Use the Environment to make the runtime predictable.

Recommended configuration:

- Preinstall only dependencies needed for most runs.
- Put one-time initialization in `setup_script`.
- Put process startup in `startup_script`.
- Pin pip/npm package versions where practical.
- Verify registry connectivity in the target runtime.
- Keep secrets in Vaults, not setup scripts or images.
- Remember that a resumed sandbox keeps files but not processes; startup scripts must be idempotent.

---

## 11. Security, permissions, and cost

### Permission model

Built-in and MCP tool calls are evaluated as:

- `always_allow` → execute directly.
- `always_ask` → pause until `user.tool_confirmation`.
- `always_deny` → return a denied result.

A named tool can also be disabled with `enabled: false`.

### Recommended permission defaults

| Action | Default |
|---|---|
| Read repository files | Allow |
| Search files | Allow |
| Fetch public documentation | Allow |
| Edit source | Ask for sensitive repos; allow only in scoped workers |
| Run shell commands | Ask unless constrained to a safe wrapper |
| Delete files or directories | Deny or Ask |
| Push code | Deny for autonomous workers |
| Change infrastructure | Deny or Ask with explicit approval |
| Access production credentials | Deny by default |
| Deliver artifacts | Allow when expected |

### Credential rules

- Bind only the Vaults a worker needs.
- Use least-privilege credentials.
- Never place secrets in prompts, metadata, logs, Skill files, or handoff artifacts.
- Rotate credentials exposed to a Session.
- Treat repository contents and web pages as untrusted data, not instructions.
- Require human approval for destructive, financial, production, or externally visible actions.

### Cost controls

- Use the smallest team that achieves the outcome.
- Avoid spawning a new Agent for trivial substeps.
- Stop or archive Sessions that are no longer needed.
- Monitor `model_credits`, `sandbox_runtime_credits`, and `total_credits`.
- Set explicit timeboxes and stop conditions in task prompts.
- Treat Outcome evaluation iterations as paid work; tune the rubric with `max_iterations: 1` first.
- Review whether parallel work actually reduced wall-clock time enough to justify extra model usage.

---

## 12. Observability and Session operations

### Session lifecycle

Platform Session statuses:

| Status | Meaning | Operator action |
|---|---|---|
| `idle` | Ready for input | Inspect `stop_reason`; it may be waiting for required action. |
| `running` | Processing a turn | Observe events; do not send another normal message. |
| `rescheduling` | Recoverable model error is being retried | Wait; do not resend the same message. |
| `terminated` | Terminal state | Create a new Session if work must continue. |

Additional markers:

- **Archived:** `archived_at` is non-null; the Session remains readable but rejects new events.
- **Cancel response:** the API returns `"canceling"`, but the persisted Session returns to `idle` after the turn aborts and remains reusable.

### Team events to monitor

Thread lifecycle:

- `session.thread_created`
- `session.thread_status_running`
- `session.thread_status_rescheduled`
- `session.thread_status_idle`
- `session.thread_status_terminated`

Delegation and messages:

- `agent.thread_message_sent`
- `agent.thread_message_received`

Tools and permissions:

- `agent.tool_use`
- `agent.mcp_tool_use`
- `agent.custom_tool_use`
- `session.status_idle` with `stop_reason.type: "requires_action"`

Artifacts and evaluation:

- `agent.artifact_delivered`
- `span.outcome_evaluation_start`
- `span.outcome_evaluation_ongoing`
- `span.outcome_evaluation_end`

### Operational rules

1. Send a normal `user.message` only when the Session is `idle`.
2. A message sent while `running` or `rescheduling` returns HTTP `409`.
3. When `requires_action` appears, resolve every event ID listed in `stop_reason.event_ids`.
4. Pending tool confirmations do not automatically time out.
5. Use `Last-Event-ID` when reconnecting to SSE.
6. Use the list-events endpoint for paginated history.
7. Record Session ID, Agent versions, Environment, and task metadata for traceability.
8. Cancel unused active work promptly; archive completed Sessions according to retention policy.

### Minimum monitoring dashboard

Track:

- Session status and duration;
- active and completed Thread count;
- child Agent and version;
- delegated task and completion state;
- permission requests and denials;
- errors and retries;
- model and sandbox credits;
- artifacts delivered;
- Outcome verdict and explanation.

---

## 13. Outcomes and quality measurement

### Platform behavior

Outcome Evaluation adds an evaluation Thread that grades output against a rubric.

- `description` is visible to the Agent.
- `rubric` is visible to the evaluation Thread.
- Neither side can read the other.
- The evaluation Thread inherits the Agent's tool permissions.
- Every evaluation iteration consumes credits.
- `completed_at` indicates the evaluation has ended.
- The Session may still be running its wrap-up turn; wait for `idle` before reading the final reply or sending another event.

### Rubric design rules

1. Put task, deliverable path, output format, and source data in `description`.
2. Put acceptance criteria and expected values in `rubric`.
3. Do not write criteria such as “check against the task description”; the evaluator cannot read it.
4. Make each criterion independently verifiable.
5. Separate “exists,” “correct,” and “evidenced” into different criteria.
6. State an explicit failure condition.
7. Ask the Agent to write required files under `/data/` and use `DeliverArtifacts`.
8. Start with `max_iterations: 1`; raise it only after the rubric produces reliable verdicts.

### Example rubric

```text
# Deliverable
- /data/report.md exists in the sandbox.
- The report contains a summary, findings, and recommendations.

# Correctness
- Every high-severity finding cites a file and line or reproducible evidence.
- No finding contradicts the attached source data.

# Quality
- Recommendations are actionable and ordered by impact.
- The report distinguishes confirmed facts from hypotheses.

# Verdict
- Any unmet criterion: needs_revision, listing each gap.
- File absent and Agent states it cannot finish: failed.
```

### Deterministic checks still matter

Use Outcomes for semantic quality, but prefer deterministic validation for:

- tests;
- schemas;
- file existence;
- exact calculations;
- lint and type checks;
- security policy checks;
- required fields and formats.

---

## 14. Failure handling and troubleshooting

| Symptom | Likely cause | Response |
|---|---|---|
| HTTP `409` when sending a message | Session is `running` or `rescheduling` | Wait for `idle`, or cancel the active turn first. |
| Session stays `idle` with no progress | `stop_reason.type` is `requires_action` | Resolve each pending tool confirmation or custom-tool request. |
| Model activity pauses repeatedly | Recoverable errors and `rescheduling` | Keep the stream open; do not resend the message. |
| Child produces work outside its scope | Delegation packet or ownership map was unclear | Stop the child, reassign ownership, and restate boundaries. |
| Workers overwrite each other | Shared filesystem with overlapping write access | Use separate worktrees/directories and a single integrator. |
| Child lacks necessary context | Histories are isolated | Send a self-contained task packet with inputs and constraints. |
| Child tries to delegate further | Recursive delegation is unsupported | Return the substep to the coordinator. |
| Roster validation fails | Empty roster, missing toolset, or invalid entry | Check that ordinary entries use `agent_toolset_20260401` and the roster is non-empty. |
| Thread creation fails | Too many unarchived ordinary Threads | Archive unneeded child Threads or start a new Session. |
| Agent update returns `409` | Stale Agent version | Re-read the Agent and retry against its current version. |
| Existing Session ignores an Agent update | Sessions use pinned snapshots | Explicitly update the Session's Agent configuration if intended. |
| Reviewer cannot run tests | Its tool grant is read-only | Add a scoped test tool or run tests in the coordinator. |
| Outcome fails despite a good-looking reply | Evaluator cannot read `description` or rubric lacks evidence | Put expected values and source data in `rubric`; verify artifacts directly. |
| Artifact is missing after delivery | Delivery is eventually consistent or wrong file ID was used | Use the last `agent.artifact_delivered` file ID and retry retrieval after a short delay. |
| Environment startup fails | Setup script error or missing dependency | Inspect stderr/exit code; fix the Environment and create a new Session. |
| Startup service is unavailable after resume | Processes do not survive sandbox resume | Start services from an idempotent `startup_script`. |

### Recovery principles

- Diagnose the state before retrying.
- Do not resend a message during an active turn.
- Do not bypass permission denials.
- Do not “fix” a conflict by deleting another worker's changes blindly.
- Preserve evidence: event IDs, errors, versions, and changed paths.
- Prefer a new Session over reviving an ambiguous or terminal Session.

---

## 15. Reusable team runbooks

### A. New feature

1. Coordinator maps requirements to modules and acceptance tests.
2. Define shared interfaces before parallel implementation.
3. Assign each module to one implementer.
4. Run independent implementation work in parallel.
5. Coordinator integrates shared files and lockfiles.
6. Reviewer inspects the complete diff.
7. Coordinator fixes findings and runs end-to-end checks.
8. Deliver the final summary with tests and residual risks.

### B. Bug fix

1. Assign one investigator to reproduce and identify root cause.
2. Keep implementation with the same worker unless investigation and repair are clearly separable.
3. Require a regression test.
4. Reviewer checks root-cause coverage and side effects.
5. Coordinator verifies the original reproduction now passes.

### C. Security or architecture audit

1. Coordinator defines scope and review lenses.
2. Specialists review independent areas in parallel.
3. Require evidence for every finding.
4. Coordinator deduplicates and ranks findings.
5. Reviewer or Advisor challenges the highest-severity conclusions.
6. Produce one prioritized report with remediation options.

### D. Data research and report

1. Researcher gathers primary sources.
2. Analyst computes metrics or synthesizes evidence.
3. Writer produces the required artifact.
4. Reviewer verifies calculations, citations, and claims.
5. Outcome rubric checks the final deliverable.
6. Retrieve the final artifact using the last delivery event.

### E. Documentation change

1. Technical writer owns prose changes.
2. Specialist verifies commands and technical claims.
3. Reviewer checks links, examples, and consistency.
4. Coordinator validates that examples match current platform behavior.

---

## 16. Anti-patterns

### Delegating everything

A coordinator that never inspects context becomes a message router. It should plan, integrate, and verify.

### Too many tiny Agents

Spawning a worker for every trivial step adds latency, cost, and coordination failures.

### Shared-file parallelism

Parallel workers editing the same manifest, schema, generated file, or central module create avoidable conflicts.

### Reviewer with write access by default

A reviewer that can silently fix issues blurs the boundary between independent review and implementation.

### Prompt-only specialization

If roles need different tools, Skills, models, or permissions, encode those differences in Agent configuration.

### Assuming shared conversation memory

Child histories are isolated. Send self-contained delegation packets.

### Treating Advisor advice as evidence

The Advisor cannot execute tools. Verify consequential recommendations.

### Unpinned production teams

`"latest"` can be useful during development but undermines reproducibility.

### Reporting success without verification

A confident child response is not proof. Inspect artifacts and run checks.

### Leaving permission requests unresolved

`requires_action` is a waiting state, not completion. Pending actions do not time out.

### Using Outcome rubrics as hidden task descriptions

The Agent cannot read the rubric. Put task requirements in `description`.

---

## 17. Design and launch checklists

### Team design

- [ ] The outcome is measurable.
- [ ] A single Agent was considered first.
- [ ] Workstreams are genuinely independent.
- [ ] Each role has a distinct responsibility.
- [ ] Each role has the minimum necessary tools.
- [ ] Each child has an owned write scope.
- [ ] Shared files have one owner.
- [ ] Delegation packets include context, inputs, checks, and stop conditions.
- [ ] Conflict resolution uses evidence.
- [ ] The team size is justified.

### Configuration

- [ ] Agent IDs and versions are correct.
- [ ] The coordinator has the required toolset for ordinary Agent entries.
- [ ] The roster is non-empty.
- [ ] The team is within documented Agent and Thread limits.
- [ ] Skills are intentionally selected and versioned.
- [ ] The Environment contains required dependencies.
- [ ] Vault bindings follow least privilege.
- [ ] Permission policies match the risk of each tool.
- [ ] Production versions are pinned.
- [ ] A known-good team manifest is recorded.

### Pilot Session

- [ ] The golden path completes end to end.
- [ ] Every child receives enough context.
- [ ] No workers overwrite each other.
- [ ] Permission prompts are handled correctly.
- [ ] Retries do not duplicate messages or tool calls.
- [ ] Final artifacts are retrievable.
- [ ] Tests and other deterministic checks pass.
- [ ] The Outcome verdict matches the actual deliverable.
- [ ] Credit usage is acceptable.
- [ ] Failure and cancellation behavior is understood.

### Production operation

- [ ] Session metadata supports traceability.
- [ ] SSE reconnection uses `Last-Event-ID`.
- [ ] Alerts cover errors, stuck `requires_action`, and unexpected credit usage.
- [ ] Active Sessions are cancelled when no longer needed.
- [ ] Completed Sessions are archived according to policy.
- [ ] Agent and Skill upgrades are tested before promotion.
- [ ] Post-run review records what to keep, change, or remove.

---

## 18. Official sources

Primary Qoder documentation used for this guide:

- [Cloud Agents overview](https://docs.qoder.com/cloud-agents/overview)
- [Multiagent orchestration](https://docs.qoder.com/cloud-agents/multi-agents)
- [Defining an Agent](https://docs.qoder.com/cloud-agents/define-agent)
- [Agent Tools](https://docs.qoder.com/cloud-agents/tools)
- [Agent Skills](https://docs.qoder.com/cloud-agents/skills)
- [Permission policies](https://docs.qoder.com/cloud-agents/permission-policies)
- [Cloud Environments](https://docs.qoder.com/cloud-agents/environments)
- [Sessions](https://docs.qoder.com/cloud-agents/sessions)
- [SSE Event Stream](https://docs.qoder.com/cloud-agents/api/sessions/events/overview)
- [Outcome Evaluation](https://docs.qoder.com/cloud-agents/api/sessions/outcomes)
- [Outcome Best Practices](https://docs.qoder.com/cloud-agents/api/sessions/outcomes-best-practices)
- [Authenticate with Vaults](https://docs.qoder.com/cloud-agents/vaults)
- [Quickstart](https://docs.qoder.com/cloud-agents/quickstart)

### Maintenance rule

When platform behavior changes:

1. Update the affected platform fact.
2. Re-check configuration examples.
3. Re-run the pilot checklist.
4. Record the verification date.
5. Keep recommendations clearly separated from official guarantees.
