
# CODEGRAPH-FIRST POLICY

## Objective
Minimize LLM token consumption while preserving code accuracy.

## Mandatory workflow

1. Before exploring the codebase, query CodeGraph through its MCP tools.
2. Use CodeGraph to identify relevant files, symbols, callers, callees and dependencies.
3. Retrieve only the code context necessary for the current task.
4. Never read entire directories or large files without a concrete reason.
5. Avoid repeating queries or rereading unchanged files.
6. Before modifying a symbol, inspect its callers and dependencies.
7. Before changing interfaces, inspect all affected consumers.
8. Use source code as the final authority. Verify graph findings against actual files.
9. Run focused tests before broader test suites.
10. Refresh or synchronize CodeGraph after structural code changes, using supported commands.

## Token efficiency

- Prefer targeted graph queries over broad repository exploration.
- Avoid dumping complete graph results into the model context.
- Summarize findings before expanding the investigation.
- Do not repeat information already established in the current task.
- Request additional context only when needed.
- Keep tool output concise.

## Safety and correctness

- Never assume graph information is perfectly up to date.
- Never modify code based solely on inferred graph relationships.
- Preserve existing architecture and interfaces unless explicitly authorized.
- Do not sacrifice verification for token savings.

## Default principle

CODEGRAPH FIRST → SELECTIVE CONTEXT → SOURCE VERIFICATION → IMPLEMENTATION → TESTING

