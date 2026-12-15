# Plane workflow for seats (operator decision 2026-12-15)

Work is tracked in Plane, project **GRAG** (GraphRAG Precision, id bfd4e9a9-1ffb-4813-88f8-e44fc3ddd354). The lead assigns a seat by queue row that NAMES the issue (for example GRAG-93). The seat then:

1. Reads the issue (get_issue_using_readable_identifier, or list_project_issues) and the queue row. The queue row stays the work order; the issue is the record.
2. Sets the issue to **In Progress** (state 45b07a8b-d833-4816-bba2-96e164e217d3) when it starts.
3. Adds a **comment at each milestone** (add_issue_comment): what was done, counts, ids, the path of the report/branch/commit. Comments carry NO corpus text, no quotes from documents or answers, no secrets or key values.
4. When finished, posts a final comment with the report path and moves the issue to **In Review** (state 9ce509e0-7450-4c47-9003-906eb6ccf749). The seat then hands back through the queue as usual.
5. If blocked, comments the blocker and leaves it In Progress; the lead resolves it.

Rules: seats NEVER set **Done** or Cancelled (the lead or the operator closes: Done b318940a-53cb-40f7-b03c-3b5978287698), never delete or edit other seats' issues, never create issues in other projects, never touch projects other than GRAG. Plane access is the Plane MCP server (pi seats: ~/.pi/agent/mcp.json entry `plane`; restart the seat or reload MCP if the tools are not visible). If Plane is unreachable, say so in the hand-back and continue: the queue row is authoritative, the lead mirrors the status.
States in GRAG: Backlog 29aa98ad-bdcd-4879-b3d7-d8fc8a0c77fd, Todo 97f5df42-a16b-401b-89b5-cad973c90da8, In Progress 45b07a8b-d833-4816-bba2-96e164e217d3, In Review 9ce509e0-7450-4c47-9003-906eb6ccf749, Done b318940a-53cb-40f7-b03c-3b5978287698, Cancelled 4b69a7bb-2d63-4d45-b551-b3f53b94f54c.
Image ingestion work uses label `image-ingest` (3b11c935-840c-4a96-abcc-b70c31db5d49) and module "Image ingestion" (ac05c823-bca7-442b-a2cc-340c5be55f92), issues IMG-01..IMG-12 = GRAG-92..GRAG-103.
