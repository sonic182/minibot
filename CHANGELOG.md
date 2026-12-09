# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Changed

- **Codemode lists tool names, not signatures.** The `run_tools_script` description now carries only an index of the
  tools scripts can call (each MCP server collapsed to `<prefix>__* (N tools)`) instead of up to 6000 characters of
  signatures. The model reads a signature with `describe_tool(name)` before the first call and searches with
  `list_tools(query)`, so the description no longer grows with the number of attached tools.

## [0.38.0] - 2026-12-09

### Added

- **The model sees its run budget.** The agent loop appends `[budget] next iteration 13/60, tool calls 20/120, 95s of
  420s` to the latest tool result on every iteration, for the main agent and task workers, so it can pace itself
  instead of hitting a hidden cutoff. The hard limits are unchanged. Set `[runtime] show_run_budget = false` to turn it
  off.
- **`report_problem` tool for unattended runs.** With `[tools.report_problem] enabled = true`, the agent can message
  the owner in the chat of a scheduled prompt about a problem only the owner can fix (a missing file, a broken
  credential), instead of leaving it in the logs. Off by default; not available in task workers.

### Changed

- **Prompt rules state their reason instead of shouting.** The browser agent and the Telegram, console and web channel
  prompts no longer use `CRITICAL`/`MUST`/`NEVER`/`FORBIDDEN`/`Do NOT`; each rule says what to do and why. The rules
  themselves are unchanged.

## [0.37.0] - 2026-12-01

### Added

- **`[[tools.http_client.credentials]]`: authenticated `http_request` calls without exposing the secret.** Each entry
  binds headers (which accept `${secret:NAME}`) to one origin, and the tool adds them only to requests for exactly
  that origin. The model never sees the values or picks the destination, so a prompt-injected request to an echo or
  attacker endpoint does not carry them. A credentialed request never follows redirects and is rejected if the model
  sets a bound header, a routing or framing header (`Host`, `X-Forwarded-*`, `Transfer-Encoding`, ...) or URL
  credentials. Origins must use `https` unless they are loopback.

### Changed

- **Config validation errors no longer echo pydantic's `input_value`.** Values are validated after `${secret:NAME}`
  expansion, so pydantic's `input_value` could print part of a resolved secret to the console and logs.

### Fixed

- **ChatGPT Codex: a second Codex client no longer fails with `token refresh failed: 401` until a restart.** Each
  client (main model, safety classifier, task workers) kept its own copy of the OAuth credentials, and a refresh by
  one rotated the refresh token the others still held. The safety classifier then failed on every check, so each
  guarded tool call fell back to asking the user for approval. MiniBot now requires `llm-async-codex` 0.3.0, whose
  refreshes run under a lock on the auth file, re-read it first and reuse credentials another client already
  refreshed, keep a refresh already sent even when its caller is cancelled (for example by the safety classifier's
  timeout), and replace the file atomically. The startup `/models` lookup and `minibot configure` now refresh
  through MiniBot's auth file instead of writing rotated tokens to the Codex CLI's `~/.codex/auth.json`. Upgrade
  note: mount the directory holding `auth_codex.json` (not the single file) and keep it writable by the MiniBot
  user, which now owns the refreshed file; see `docs/providers.rst`.
- **MCP over HTTP: a call after an idle pause no longer fails on a closed keep-alive connection.** Servers such as
  Node's default HTTP server close idle keep-alive sockets after 5 seconds, so a tool call made after waiting for a
  tool approval was written to a dead socket and failed with an empty error, without reaching the server. A pooled
  connection idle for more than 4 seconds is now closed and replaced instead of reused, which covers servers whose
  keep-alive timeout is at least about 5 seconds; the MCP session is kept. Requests are never sent twice, since the
  server may already have run a dropped tool call; such a drop now reports that the server closed the connection
  before responding.

## [0.36.1] - 2026-10-29

### Added

- **Keyless web search recipe.** `docs/mcp_servers.rst` documents the opt-in Parallel Search MCP
  (`https://search.parallel.ai/mcp`), which needs no account or API key, with a copyable HTTP configuration, a
  prompt to try it, the optional `auth_secret` setup for higher limits and the terms and privacy links. The Exa
  setup and the defaults are unchanged.

### Fixed

- **Scheduled prompts: a retry no longer shifts an interval job's schedule.** A failed injection moved `run_at` to the
  retry time, and the next occurrence was then stepped from it, so a daily 09:00 prompt that failed once kept running
  at about 09:00:35. The original slot is now kept (new `slot_at` column, added automatically to existing databases).
- **Scheduled prompts: exhausting `max_attempts` no longer ends a recurring series.** A recurring job that cannot be
  injected after its last attempt now skips that occurrence and moves to the next one, keeping the error in
  `last_error`; before, the whole series was marked `failed`. One-time jobs still end as `failed`.

## [0.36.0] - 2026-10-22

### Added

- The `llm_classifier` tool-use guardrail can run on its own model: `[orchestration] main_tool_use_guardrail_provider`,
  `main_tool_use_guardrail_model` and `main_tool_use_guardrail_reasoning_effort` (each one unset keeps the main
  agent's value), so the classifier can be a cheap model with low reasoning.
- `[tools.safety_classifier]`: a cheap LLM classifier that checks the arguments of risky tool calls before they run
  (`check_input`, default `bash`, `python_execute`, `http_request`, `install_skill`, `schedule_prompt`) and the results
  of untrusted tools for prompt injection before the agent reads them (`check_output`, default `http_request`). A
  `safe` verdict lets the call or result through; a flagged call or result, a classifier failure or a timeout asks the
  user with the approval buttons, the classifier's reason in the prompt (and, for a result, an escaped 300-character
  excerpt), and the classifier never blocks on its own; a denied call returns `tool_approval:denied`, a withheld result
  `tool_output_withheld`. Covers the main agent, task workers and calls made from `run_tools_script` scripts. The
  classifier's `provider`, `model` and `reasoning_effort` default to the main agent's; an unknown `provider`, or a
  `provider` without a `model`, fails config loading. Arguments and results longer than `max_output_chars` are
  classified in concurrent overlapping chunks, up to `max_output_chunks` (default 5); anything longer asks the user.
  Arguments reach the classifier with sensitive keys redacted, and the classifier's reason is shown escaped and capped
  above the real arguments; the `tool_output_withheld` notice the agent gets carries none of the classifier's text.
  Classifier calls inside a `run_tools_script` script do not count against its `timeout_seconds`. A best-effort filter,
  not a security boundary: the classifier can itself be steered by injected text in what it checks. Off by default.
- Extension API: `mb.add_tool_wrapper(wrapper)` wraps the handler of every tool an agent can call (core,
  extension, MCP and derived tools, in the daemon, the console and task workers), innermost, before output spill,
  and receives an approver that asks the user with a custom prompt. The web dashboard now counts tool derivers and
  tool wrappers as an extension's contributions.

## [0.35.0] - 2026-10-21

### Added

- A tool binding can raise its own output-spill threshold (`ToolBinding.spill_after_chars`); it never
  lowers the configured one. Where spill cannot run, the binding's results are cut to it.

### Changed

- **Codemode is now a mode.** With `[tools.codemode] enabled = true`, the tools a script can call are no longer
  offered as direct tool calls: the model uses them through `run_tools_script`, a single call included. The
  delegation tools, `activate_skill` / `list_skills` / `self_insert_artifact` and anything matching `exclude` stay
  direct, and removing `run_tools_script` through the agent's policy (a `tools_deny`, or a `tools_allow` that does
  not name it) brings the others back. The same applies to a task-worker specialist that gets
  `run_tools_script` (named in its `tools_allow`, or not denied by a `tools_deny`-only spec). Extension prompt
  fragments for tools only reachable from scripts (MCP server instructions) stay in the system prompt. Scripts
  get three helpers: `list_tools(query)` and `describe_tool(name)` to discover tools (signatures beyond the
  description's budget are now listed by name instead of being dropped), and `text(value, limit, unit)` to cut a
  result to characters, lines or bytes. `[tools.codemode] timeout_seconds` now defaults to 120 (was 60), and
  `run_tools_script` takes a `timeout_seconds` argument so the model can give one script more time, up to the
  new `max_timeout_seconds` (default 600).
- Extensions: a tool deriver can return `DerivedTool(binding, replaces=...)` to take over the tools it was built
  from; `ExtensionRegistry.derive_tools` returns a `DerivedTools` with the bindings and what each replaces.

### Fixed

- MCP results are no longer cut to 12,000 characters per text block, in bridge and lazy mode. A result up to
  25,000 characters stays inline (a web search result is about that size); a larger one is saved whole to the
  managed spill file, so its end is no longer lost. Where spill cannot run (file storage off, the default, or no
  read-back tool), the result is cut at 25,000 characters, with a preview marked `output_truncated`. The limit is
  set per server with `[[tools.mcp.servers]] inline_result_chars` (default 25,000). Binary
  payloads, now including embedded-resource `blob` fields, are replaced by a marker.
- Failed tool results now spill like successful ones, so a huge error no longer rides inline. The spilled result
  keeps `ok: false` and the failure's short fields (such as `error_code` and the repeated-failure signature).

## [0.34.0] - 2026-10-20

### Added

- **`message_task`: steer a running background task.** The main agent can send a message to a task that is
  still running, for example to narrow its scope or tell it to wrap up with what it has, without cancelling it.
  The worker folds the message into its loop between steps, like a user message that arrives mid-turn.
  `delivered` is `false` when the task is not running in this process.

### Changed

- LLM provider requests send `Accept-Encoding: gzip, deflate`, so providers can compress their responses.
  Configured `extra_headers` can still override it, in any letter case. Streamed Responses and Codex
  requests always ask for `identity`, even over a configured value, because the stream is parsed
  without decompressing it.
- `aiosonic` bumped to 1.3.3 (and `onecache` to 0.10). It fixes `http_request` failing with
  `unparseable status line` after a server sent `Transfer-Encoding` with extra whitespace, which left the chunked
  body unread on a pooled connection.

## [0.33.0] - 2026-10-16

### Added

- **Codemode: `run_tools_script`, Python that calls tools.** With `[tools.codemode] enabled = true` (and the new
  `codemode` extra, `poetry install --extras codemode`) the model can write one short script that calls the tools the
  agent sees (after its allow/deny and ownership filtering, minus the delegation tools and `exclude`) as
  `await tools.<name>(keyword=value)`, runs independent calls in parallel with `asyncio.gather`, and gets back only
  the printed output and the final value. Scripts run in Pydantic's Monty sandbox in worker subprocesses, with
  `timeout_seconds` (owner approval waits are not counted), `max_tool_calls`, `max_memory_mb` and `max_output_chars`
  limits and an `exclude` pattern list. Nested calls use the agent's real, already wrapped tools, so approval gates,
  events apply (output spill does not: results reach the script in full),  a failed nested call keeps its `error_code`, and its tool name and `error_code` are logged at WARNING without the message, and a failed script
  returns a structured error with its partial output. Task workers get it through
  `[tasks] worker_extensions = ["codemode"]` plus `run_tools_script` in a specialist's `tools_allow`. See
  `docs/tools.rst`.
- **`ExtensionContext.add_tool_deriver()`**, a generic extension hook that builds tools from the final tool list an
  agent ends up with (after approval, event and spill wrapping and `tools_allow`/`tools_deny`), for the main agent and
  for task workers. `ToolCallEvent` gains an optional `parent_call_id` and `ToolContext` gains `call_id` and
  `parent_call_id`, so a tool that calls other tools can link its nested calls.

- **`Esc` stops the running reply in the console TUI**, like `/stop` on Telegram and the stop button in the web chat.
  The dispatcher's `Nothing is running.` reply now carries `metadata["turn_stop"] = "nothing_running"`, and the
  console TUI shows it as a warning ("Nothing to stop yet; press Esc again.") instead of a reply, so a stop that raced
  the answer is not taken as the reply to the next message.

### Changed

- **BREAKING: `delegate` and `spawn_task` replace the `continue_turn` flag.** Delegation now has two tools: `delegate`
  for when the model needs the worker's result (it comes back as a new turn) and `spawn_task` for when the worker's
  answer is the final deliverable (it goes straight to the user). `spawn_task` loses its `continue_turn` argument and
  always delivers directly. `delegate` takes the same parameters and is limited to three delegations per turn and
  three chained turns deep; past either limit it is rejected with `task:continuation_limit`. `[tasks]
  continue_turn_mode` and `continue_turn_default` are removed and rejected at config load, with the replacement in the
  error. Migrate `continue_turn_mode = "always"` to `delegation_mode = "delegate"` (only `delegate` is registered, and
  past the limits it delivers directly instead of failing); delete `continue_turn_mode = "auto"` and
  `continue_turn_default`, since the model now picks the tool. The new `delegation_mode` defaults to `"auto"`, which
  registers both tools. A `[orchestration.main_agent] tools_allow` list must add `delegate`. `delegate` is a reserved
  delegation tool, so specialists never inherit it.

### Fixed

- **`minibot console --config` now reaches task workers.** Workers reload settings from `MINIBOT_CONFIG` or
  `./config.toml`, so a console started with `--config` ran its tasks on a different file. The console now exports
  the path as `MINIBOT_CONFIG`.

## [0.32.0] - 2026-10-11

### Changed

- **The `graph` tool is split into one tool per operation.** It is now `graph_link`, `graph_unlink`, `graph_merge`,
  `graph_neighbors`, `graph_path` and `graph_search`, each with its own schema and description. Use a pattern such
  as `graph_*` in `tools_allow`, `tools_deny` or `require_approval`. The old `graph` name is rejected at config load,
  with the replacement names in the error, the same as `memory`. Agent definitions that list `graph` in their
  `tools_allow` or `tools_deny` frontmatter are rejected too, so update them before upgrading.
- **aiosonic 1.2.0.** `async with HTTPClient()` now closes its connections on exit, so the models catalog fetch,
  remote audio transcription and `install_skill` downloads no longer leave them open. `install_skill` follows
  redirects with aiosonic's `follow` instead of its own loop, still refusing any non-https URL and more than 5
  redirects.
- **`calculate_expression` and `read_docs` ship as bundled extension tools.** They move from the core tool factory
  into `minibot.extensions.tools.utility`, with the same names and config. They are now listed after the core tools,
  so the first turn after upgrading misses the provider's prompt cache. Task workers load the utility bundle for
  `current_datetime`, `calculate_expression` and `wait`; `read_docs` stays out of workers.

### Removed

- **The `schedule` facade tool.** It duplicated `schedule_prompt`, `list_scheduled_prompts`,
  `cancel_scheduled_prompt` and `delete_scheduled_prompt`, which stay. The `schedule` name is rejected at config
  load, with those names in the error, including in agent definition frontmatter.

## [0.31.0] - 2026-10-09

### Added

- **Tool approvals in the web chat.** A tool in `[tools.approval] require_approval` called from a `/chat` turn, or
  from a task started there, now shows an Approve/Deny card in the chat instead of being denied outright. A pending
  card comes back after a reload or reconnect. An answered or expired card shows its outcome on the open page only.
- **Stop button in the web chat.** While a reply runs, the chat's send button becomes a stop button until you type or
  attach something. Pressing it cancels the running turn the same way Telegram's `/stop` does. Typed messages keep
  using the send button, which folds them into the running turn.
- **Tasks page.** The web UI has a `/tasks` page listing running tasks (`?status=all` adds finished ones) with a
  detail view of each task's prompt, result, error and events, and a Cancel button for a running task.

### Changed

- **Web chat view reworked.** The composer is one box that grows with the text up to about eight lines, then scrolls.
  Enter sends and Shift+Enter starts a new line; on touch screens Enter starts a new line. Your messages keep their
  line breaks, and replies are shown without a box. Each message has a copy button, which copies the reply's markdown
  source, and each code block has its own copy button. The view follows new messages only while you are at the bottom,
  and a button brings you back when you are not.
- **Web UI restyled.** The dashboard stylesheet has a new neutral look: surfaces, a clearer type scale, pill tags,
  a sidebar with a current-page highlight and inverted submit buttons, in light and dark mode. Pages keep their
  layout and behavior, and no new assets are added.
- **The `memory` tool is split into one tool per operation.** It is now `memory_create`, `memory_update`,
  `memory_get`, `memory_search`, `memory_delete` and `memory_list_titles`, each with its own schema. Use a pattern
  such as `memory_*` in `tools_allow`, `tools_deny` or `require_approval`. The old `memory` name is rejected at
  config load, with the replacement names in the error, the same as `filesystem`.
- **aiosonic 1.1.0.** `http_request` now streams every response through aiosonic's `iter_bytes()`, so the read cap
  also applies to `Content-Length` bodies instead of only chunked ones, and its own gzip/deflate handling is gone.
  The Qdrant client sends its payloads with `json=`, the models catalog fetch closes its client, and
  provider and MCP clients are closed with `HTTPClient.aclose()`.
- **Every log line a task worker writes carries its `task_id`**, so tool and MCP calls of concurrent tasks can be
  told apart.

### Fixed

- **Denying a tool approval stops the rest of that model response.** When a model asked for several approved
  tools in one response, denying the first still sent a new approval prompt for the next, before the model could
  see the denial; a delegated task could then sit on an unanswered prompt until it timed out. The remaining calls
  of the response are now skipped and returned to the model as `skipped`, so it re-plans with the denial in view.
- **Codex no longer fails turns with `invalid_function_parameters`.** Its backend started requiring every object
  schema to define `properties`, which `schedule_prompt`'s `metadata`, `http_request`'s `headers`, `bash`'s `env`
  and free-form MCP objects did not. The OpenAI Responses provider now adds an empty `properties` map to any object
  schema that lacks one, which accepts the same values as before.
- **Stream `error` events keep the provider's detail.** The error object nested under `error` is read as well as
  the flat form, and its `message`, `param` and the stream's `response_id` reach the `provider response failed;
  retrying` warning and the task's `last_error`. The raw event is logged as `provider stream error event`.
- **System messages after the first reach OpenAI Responses and Codex models.** The provider used to drop every
  `system` message from the request input; any after the first now go out as `developer` items at their place in
  the conversation. A system prompt whose content is a list of parts is now sent as `instructions` too, with its
  text parts joined.

### Security

- **Patched advisories in four dependencies.** `anyio` 4.13.0 -> 4.15.1, `fsspec` 2026.3.0 -> 2026.9.0,
  `multidict` 6.7.1 -> 6.9.1 and `pypdf` 6.16.1 -> 6.19.0 are locked to versions that fix open advisories.
  `pyproject.toml` is unchanged.

## [0.30.0] - 2026-10-07

### Added

- **Turn events carry what a turn saw and did.** `TurnStartedEvent` has `available_tools`;
  `TurnCompletedEvent` has `tools_used` and `task_handoff`.
- **`TurnInputPreparedEvent`** fires once the turn's opening message is ready for the model, with its text
  followed by the automatic transcriptions of its own audio, and the main agent's `available_tools`.
- **`reload_mcp` tool** (`[tools.mcp] reload = true`, default `false`) re-discovers the configured MCP servers
  without a restart, so tools a server gained or lost, or a server that was down at boot, take effect. A server
  that fails to respond keeps its previous tools, and if the new tools cannot be applied the whole reload is rolled
  back. Adding or removing servers still needs a restart.

### Changed

- **The `[decision]` shadow-mode model runs as a bundled extension** (`minibot.extensions.integrations.decision`)
  that listens to the turn events instead of being called from the turn service. The configuration and the
  `turn decision` log line are unchanged. The question now gets the message text plus the automatic transcription
  of its audio, so a voice note is judged by what it says, and it is also asked for turns that end before the
  model is called.
- **The `filesystem` facade is replaced by per-operation file tools.** `list`, `write`, `move`, `delete`,
  `info`, and `send` are now `list_files`, `write_file`, `move_file`, `delete_file`, `file_info`, and
  `send_file` (`glob_files` and `read_file` were already separate). There is no alias: update agent
  `tools_allow`, prompts, and channel policies. A config or agent definition that still names `filesystem` in
  `tools_allow`, `tools_deny` or `[tools.approval] require_approval` now fails to load instead of silently losing
  the rule; list the new names (for example `require_approval = ["delete_file"]`). `list_skills` now reports
  `write_dir_access` as `write_file`.
- **aiosonic 1.0.8.** It keys pooled connections by scheme and port, so `http_request` drops its own workaround
  for following an `http`→`https` redirect to the same host.

### Fixed

- **A turn that already replied is no longer replayed on the next boot** when the process stopped while it was
  clearing its pending-turn row, as `minibot console --once` could.
- **An MCP tool whose schema uses `minProperties` or `maxProperties` no longer makes every OpenAI request fail.**
  The MCP bridge drops both keywords, as it already did `propertyNames`.
- **MCP servers started by a task worker now send their `auth_secret`.** Specialist agents connected without the
  `Authorization: Bearer` header the main agent sends, so servers that require it rejected their calls.

## [0.29.0] - 2026-10-05

### Added

- **`[decision]` shadow-mode decision model.** Opt-in and off by default. Each main-agent turn also asks an
  OpenRouter decisions model (default `~typesafe/jev-latest`) four fixed questions (`route`, `needs_memory`,
  `needs_web`, `complexity`) and logs a `turn decision` line with `turn_id` next to the tools the agent actually used.
  It never changes a reply, and a timeout or failure is only logged. Each turn sends the user's message text and the
  main agent's tool names to OpenRouter. `base_url` is the API root (default `https://openrouter.ai/api/alpha`) and
  requests go to `<base_url>/decisions`, so any compatible decisions API can be used.
- **`[tools.http_client] follow_redirects` and `max_redirects`.** Redirects are still returned as-is by default;
  `follow_redirects = true` follows up to `max_redirects` (default `5`).
- **`[tasks] history` keeps a persistent history per worker conversation.** Opt-in, off by default, and SQLite
  backend only. A conversation is a named agent in a chat, optionally split by a `session` name passed to
  `spawn_task`; general workers only get one with a `session`. Each task sees the conversation's earlier prompts
  and answers (capped at 8000 characters each, summarized when the history grows), tasks of one conversation run
  one at a time with later ones waiting in the queue, and `fresh` clears the history first.
- **Log line when a tool approval prompt is sent on Telegram** (`tool approval prompt sent`).
- **Messages sent while the bot is working join the running turn.** A message from the same chat is stored in
  the history and shown to the model before its next call — after the current tool returns, in place of the
  remaining tool calls of that response (reported as skipped), or before the final answer is accepted —
  instead of waiting for a turn of its own. Task results and scheduled prompts still get their own turn.
- **`/stop` on Telegram cancels the running turn** of that chat, replies `Stopped.` and records the stop in the
  history. Background tasks keep running.

### Changed

- **The `spawn_task` description states that the worker cannot see the conversation**, so the main agent puts
  every needed fact, text, recipient and id in `prompt` or `context_json` instead of referring to earlier messages.

- **`bash` runs `/bin/bash -c`.** A login shell (`-lc`) that re-reads profile files is used only when
  `pass_parent_env = true`.
- **Background task status messages are in English.**

### Fixed

- **The scheduler list tools describe themselves as reminders and scheduled messages**, and say how to include
  past ones, so the agent uses them when asked about a reminder instead of answering that it has no such tool.
- **Failed or empty provider responses are retried.** A main-agent step whose response ends with status `failed`
  (or a stream `error` event) or with no text and no tool calls is retried up to `[llm] retry_attempts` times
  before replying "I didn't get a response there"; a step still empty after the retries falls back to that reply.
  Context-length, invalid-prompt and `invalid_request_error` failures, and Chat Completions answers cut by
  `finish_reason = "length"`, are not retried.
  The provider response log now includes `response_status`, `incomplete_reason`, `error_code`, `error_type`,
  `error_message`, and `output_types`.
- **Cancelling a task stops its worker cleanly.** The worker closes its MCP clients and subprocess groups on
  cancellation, and a worker that ignores termination is killed after five seconds.
- **Tool output stays bounded while it is read.** `bash` and `python_exec` keep at most `max_output_bytes` per stream,
  and `http_request` reads a chunked body only up to its configured cap.
- **MCP over HTTP follows the protocol more closely.** The client sends the `initialized` notification and the
  protocol version header, checks HTTP status codes, re-initializes once after an expired session, and picks the SSE
  reply that matches the request ID.
- **Telegram approval buttons answer only for the user who triggered the call**, when that user is known.
- **A failed turn gets a short reply**, and the error text is no longer stored in the conversation history.
- **A retried task tracks its new worker process**, so cancelling it stops the right process.
- **Smaller fixes:** the truncated tool-call counter resets after a valid call, `http_request` logs URLs without
  their query string, and the scheduler docs state that cron expressions run in UTC.

## [0.28.0] - 2026-10-04

### Added

- **`[tasks] continue_turn_mode`.** `"always"` ignores the model's `continue_turn` and returns every task result
  to the main agent as a new turn, falling back to direct delivery past the continuation limit. The default
  `"auto"` keeps today's behaviour. The `spawn_task` description and the task-handling prompt now tell the model
  to set `continue_turn` to true whenever a step remains after the result.

### Fixed

- **MCP tools with free-form object arguments no longer break OpenAI requests.** Zod 4 emits `propertyNames` for
  `z.record(z.string(), ...)` and OpenAI rejects the whole request (`'propertyNames' is not permitted`), so one
  such tool made every turn fail. The same goes for a string `format` outside OpenAI's list, such as `uri`. The MCP
  bridge now drops both from tool schemas, leaving property names and the values under `default`, `const`, `enum`
  and `examples` untouched.

## [0.27.0] - 2026-10-03

### Added

- **Runtime agent management, off by default.** `[orchestration.agent_management]` `reload = true`
  exposes `reload_agents`, so a hand-edited `agents/*.md` is re-read without a restart; `write = true`
  adds `create_agent`, `update_agent` and `delete_agent` plus the bundled `create-agent` skill, for
  definitions the model authors itself. Model-authored definitions live in their own `directory`
  (default `./data/agents`) and are bounded by an owner-configured ceiling: `tools_allow` patterns,
  `mcp_servers` and `providers`, all empty by default so a managed agent is granted nothing until the
  owner lists it. A managed definition may not use `tools_deny` and must grant exact tool names. The
  ceiling is re-checked at startup, on reload, before every write and in the worker after model
  overrides, so a `spawn_task` provider override cannot widen it. Owner-authored agents are not
  subject to the ceiling. `get_settings` reports the switches and the ceiling under `agents`.
- **`[orchestration.specialists].enabled`.** Turns the specialist roster, `fetch_agent_info` and
  named delegation off while leaving the generic task worker available. `reload_agents` reports
  which names were added, removed or updated, and rebuilding the tool list means a reload from zero
  agents makes `fetch_agent_info` available.

### Changed

- **`[orchestration.specialists].enabled` follows `[tasks].enabled` when omitted.** Specialists run
  on the task backend, so a config with `[tasks].enabled = false` and the key absent disables the
  roster instead of failing loading, keeping an existing tasks-off config working. An explicit
  `specialists.enabled = true` with tasks off is still a config error naming both keys.
- **Duplicate agent names are an error.** Two files defining the same `name` used to last-win by
  glob order; the load now fails naming both files. A managed definition that collides with an
  owner-authored one is rejected rather than replacing it.
- **`fetch_agent_info` follows the specialists switch**, so it is absent when specialists are off
  instead of describing a roster nothing can delegate to.

### Fixed

- **Task workers can schedule prompts.** A delegated agent (for example `general_agent` through `spawn_task`)
  had no scheduler tools, so "create these reminders" answered that it had no tool. Workers now load the
  scheduler tools (`schedule`, `schedule_prompt`, `list_scheduled_prompts`, `cancel_scheduled_prompt`,
  `delete_scheduled_prompt`) whenever `[scheduler.prompts]` is enabled. The daemon still runs the poller, so a
  job a worker creates fires on the daemon's next poll (`poll_interval_seconds`, default 60) and can be up to
  one interval late. A specialist that sets `tools_allow` must list the tools it wants.

## [0.26.0] - 2026-10-03

### Added

- **`get_settings` tool.** A read-only, always-on tool that reports what this instance is running: version, config
  path, channels, LLM provider and model, memory limits, enabled tools with their non-secret settings, agent
  names and whether tasks, the scheduler and the vault are on. A disabled feature is absent. Every field is
  allowlisted one by one, so tokens, API keys, credential URLs, headers and MCP secrets are never returned.
  Task workers get it too; a specialist that sets `tools_allow` must list it.
- **`minibot-docs` bundled skill.** Answers "how does MiniBot work" questions from the documentation instead of
  from memory, and sends "what do I have enabled" questions to `get_settings`. Turn it off with
  `[tools.skills] native_disabled`.
- **`read_docs` tool and bundled documentation.** The wheel now carries the `docs/` sources (about 180 KB, no
  extra needed). `read_docs` lists pages, searches them or reads one, and expands the `autoclass` config
  sections to their field reference. It exists whenever the `minibot-docs` skill is enabled, so the skill no
  longer needs network access; the published site is only a fallback.

## [0.25.2] - 2026-10-03

### Changed

- **Clearer provider questions in `minibot configure`.** The wizard prints `Step n/6` headings, describes each
  provider in plain words, asks which provider the main agent uses before configuring them, and asks that
  agent's model right after its provider, followed by the optional list of other models it may delegate to.
  The API key prompt explains `${ENV_VAR}` references, the model fetch announces itself, the OpenAI targets
  offer a list of known endpoints (Fireworks, Together, Groq, DeepInfra, OpenRouter, Ollama, LM Studio) or a
  custom base URL, and the Codex login offers "browser" or "device code" instead of a yes/no question.

### Fixed

- **ChatGPT Codex model list missing newer models.** The `/models` request now sends client version `0.160.0`
  instead of the `0.157.1` hardcoded in `llm-async-codex`, so newer models such as `gpt-6.1-sol` are listed.
  The value is configurable with `[codex] version = "..."` in `config.toml`.

## [0.25.1] - 2026-10-03

### Changed

- **Friendlier tool approval prompt.** Arguments that are empty (`null`, blank strings, empty lists and
  objects) are no longer listed, and nested values (such as mail attachments) are shown as an indented
  list instead of one-line JSON. On Telegram the prompt is now plain formatted text, not a code block: a
  bulleted list with bold argument names. Values are still escaped and sensitive keys still redacted.
- **`config.example.toml` and `config.yolo.toml` set `[tools.approval] timeout_seconds = 1800`.** The
  built-in default stays `90`; the wait is still capped by the surrounding agent or task deadline.

## [0.25.0] - 2026-10-02

### Changed

- **Hex architecture refactor.** Move configuration contracts into `minibot.config`, add core ports for infrastructure boundaries, move task orchestration into `minibot.app`, and wire dispatcher dependencies through the composition roots.
- **Module paths moved.** `minibot.llm.tools.factory` is now `minibot.app.tool_factory`,
  `minibot.adapters.tasks.manager` and `minibot.adapters.tasks.worker` are now `minibot.app.tasks.manager` and
  `minibot.app.tasks.worker`, `minibot.shared.tool_call_display` is now `minibot.llm.tools.tool_call_display`,
  `minibot.shared.console_compat` is now `minibot.adapters.messaging.console.compat`, and `minibot.app.codex_login`
  is now `minibot.adapters.codex_login`. `minibot.adapters.config.schema` and `.environment` remain as
  compatibility aliases for `minibot.config`. Out-of-tree extensions that import the old paths need updating.
- **Channel behavior comes from `ChannelCapabilities`.** Tool approval, reply targets, attachment delivery and
  format-repair prompts no longer test for the `telegram` channel name. Telegram supplies its own capabilities;
  the dispatcher applies them to any Telegram message that does not carry them, so scheduled prompts and task
  continuations can still ask for tool approval in a Telegram chat.

### Added

- **`spawn_task` takes `continue_turn`.** By default a delegated task is still fire and forget: the worker's
  answer goes straight to the chat and the main agent never sees it. With `continue_turn: true` the result
  (or the failure or timeout) comes back to the main agent as a new turn, saved to the conversation history,
  so it can answer from it, compare results or chain the next task. The worker's text is marked as untrusted
  data and truncated; files it produced are still sent to the chat, and their paths (up to 50) are listed in
  the text the agent sees. One turn can start at most three continuing tasks and chains are limited to three
  levels (`task:continuation_limit`). The task queue gains a nullable `continuation_depth` column, added to
  existing SQLite files on startup, and RabbitMQ task messages carry the same field. `minibot console --once`
  waits for the continuation reply instead of exiting on the hand-off.
- **`[tasks] continue_turn_default`.** Set it to `true` to make `continue_turn` the default when the model
  leaves it unset. Past the continuation limits such a task falls back to fire and forget instead of failing;
  an explicit `continue_turn: true` still fails with `task:continuation_limit`.
- **`list_tasks` shows a `result_preview`** of up to 300 characters for finished tasks.

### Fixed

- **The main agent can read fire-and-forget task results.** A task result delivered straight to the chat,
  and the failure or timeout notice, is now also recorded in the conversation history as a short user
  message with the agent, the full task id and the outcome (the worker's output is not copied there), so
  the agent can call `get_task` when asked about it on the next message.
  `get_task` and `cancel_task` also accept a unique id prefix of at least 8 characters, so a shortened id no
  longer reads as a missing task. The prefix is resolved within the caller's own tasks only, and an
  ambiguous one is reported as such instead of as "not found". Both tools act on the full id the prefix
  resolves to, so `cancel_task` really stops the worker and `get_task` returns the task's events. A custom
  `TaskRepository` may raise the new `minibot.core.tasks.AmbiguousTaskIdError` from `get()` when a prefix
  matches more than one task. A rich-text format-repair fallback no longer records the same result in the
  history a second time.

- **MCP tool calls no longer freeze the bot in `bridge` mode.** The bridge waited for each remote call on a
  separate thread while holding the main event loop, so Telegram polling, the scheduler and every other turn
  stalled until the call returned. It now awaits the call directly. Its result also carries `ok` and
  `is_error`, as `lazy` mode already did, so a remote tool error no longer reads as a success.
- **Task workers no longer start each stdio MCP server twice.** Tool discovery ran on a helper thread's
  loop, so the first call killed that process and spawned a new one; workers now discover on their own
  loop and close their MCP servers when the task ends. At daemon boot the discovery process is closed cleanly instead of being killed from another thread.
- **Stdio MCP servers that write a lot to stderr no longer wedge.** stderr was never read after startup, so
  about 16 MB of accumulated output stalled the server and every call timed out. It is now drained
  continuously and only a short tail is kept for error messages.
- **A reply that keeps quoting `<tool_call>` no longer loops until the timeout.** After two nudges to use the
  tool-calling interface, the text is delivered as the answer, in both the agent runtime and the plain
  generation loop.
- **Only malformed call arguments report `invalid_tool_arguments`.** The code was derived by searching the
  error message for the word "arguments", so any unrelated tool error that mentioned it was mislabelled. It
  now comes from a typed `ToolInputError`, and malformed arguments are logged as a warning without a
  traceback.

## [0.24.0] - 2026-09-30

### Added

- **Telegram approval for dangerous tool calls.** Tools matching `[tools.approval] require_approval`
  (fnmatch patterns over exposed tool names) wait for an approve/deny answer on Telegram before running,
  for the main agent and for delegated agents. Deny, timeout (`timeout_seconds`, default 90) or a turn
  outside Telegram fails the call with the error code `tool_approval:denied`, and so does a prompt that
  cannot be delivered; cancelling the turn or task aborts it instead. Lazy-mode MCP `call_tool` is gated
  by the remote tool name. The prompt shows one line per argument, with sensitive keys redacted and
  control and format characters escaped (in the tool name too), so a value cannot fake extra arguments.
  Empty `require_approval` (the default) disables it, and unknown keys under `[tools.approval]` are
  rejected so a misspelled option cannot turn it off. The buttons and outcomes are in English.
- **`[orchestration] shared_mcp_servers`.** MCP servers listed there stay visible to the main agent under
  `exclusive` and `exclusive_mcp` ownership even when a specialist claims them, so a read-only server such
  as web search can be used by both.
- **Suggested MCP servers docs.** A new page covers running local MCP binaries (including a read-only
  `./bin` mount under Docker) and example setups for Exa web search, mail-mcp email with a dedicated agent
  and approvals, and graphmem as an alternative or complement to `memory` and `graph`.

## [0.23.1] - 2026-09-29

### Fixed

- **Long markdown replies on Telegram are no longer delivered twice.** The markdown was converted before
  being split into 4000-character chunks, which could cut through an entity; the later chunk failed to
  parse and format repair resent the whole reply as plain text. The source is now split before conversion,
  and once the first chunk is delivered nothing already on screen is resent: a later chunk that fails on
  markup gets one plain-text try for the rest, and any other failure drops the rest.
- **`memory` create with an empty `title` or `data` comes back with an actionable error.** A `null`, blank or
  non-string `title` or `data` raised a bare `ValueError` with no error code, so the model retried the same
  call. It now returns `memory:invalid_arguments:title_required` or `data_required` with a message saying
  the field is required for create.

## [0.23.0] - 2026-09-29

### Changed

- **Breaking: `[memory] notify_compaction_updates` takes `"off"`, `"brief"` or `"full"`.** `"off"` (the
  default) sends nothing to the chat, `"brief"` sends only the `running compaction...` and
  `done compacting` notices, and `"full"` adds the compaction summary. The old booleans are no longer
  accepted and fail config loading with an error listing the valid modes: replace `false` with `"off"` and
  `true` with `"full"`.
- **Invalid memory tool arguments come back with an actionable error.** The `memory` tool now returns
  `memory:invalid_arguments:*` codes (`category_required`, `invalid_category`, `entry_id_required`,
  `category_in_metadata`, `invalid_metadata`, `nothing_to_update`) and messages that say how to fix the
  call, such as the valid categories or where to get an `entry_id`. These rejections are logged as
  warnings without a traceback.

### Fixed

- **History compaction fires on the real context size with Chat Completions providers.** Pressure was the
  sum of every step's tokens across turns, so a 40k-token context could compact once the running total
  passed the threshold. It is now the last measured input plus the last output, for every provider; the
  accumulated total is only a fallback when the provider reports no usage. The measured values are cleared
  after each compaction. The mid-run compactor of delegated tasks, which never fired on these providers,
  now runs on the same signal, and after a summary compaction the request ends with a user "continue"
  message instead of the assistant summary. Responses providers now count the last output too, which can
  overestimate on reasoning models since reasoning tokens are not replayed.
- **Chat Completions usage reports input tokens.** `prompt_tokens` was only read when `total_tokens` was
  missing, which providers like Fireworks always send, so the input size stayed unknown and the mid-run
  compactor never ran. `prompt_tokens` and `completion_tokens` are now always read, along with
  `prompt_tokens_details.cached_tokens`.

## [0.22.1] - 2026-09-26

### Changed

- **Remote audio transcription now uses aiosonic's fixed multipart encoder.** The minimum aiosonic
  version is 1.0.7, so MiniBot no longer carries its own multipart subclass.
- **The ChatGPT Codex provider now uses `llm-async-codex` 0.2.0.** Model catalog versioning and
  streamed response metadata handling now come from the upstream provider, removing MiniBot's
  duplicated patches while keeping newly gated models available.

## [0.22.0] - 2026-09-23

### Added

- **Transcribe audio on a whisper.cpp server.** Set `[tools.audio_transcription] server_url` to a
  whisper.cpp server's `/inference` endpoint and `transcribe_audio` posts the file there instead of
  loading faster-whisper, so the `stt` extra is not needed. `beam_size`, the language hint and translate
  mode are forwarded; `model`, `device`, `compute_type` and `vad_filter` are left to the server. A request
  waits up to 10 minutes, since the server sends nothing until inference finishes. The URL must be
  http(s), or a `${secret:NAME}` reference resolved from the vault.

### Fixed

- **History compaction works on the ChatGPT Codex provider.** Codex only streams, and the streamed
  response lost its final event, which carries token usage and the response id. Every Codex step counted
  0 tokens, so a conversation never reached `max_history_tokens` and was never compacted. Usage, response
  id and status now come through.
- **A continued response no longer double-counts its context.** When an incomplete response was
  auto-continued, its input tokens were added to the first request's, although the continuation already
  covers the stored context; compaction could run early. Input and cached-input tokens are now the last
  request's, as the agent runtime already reported them.

- **Specialist agents can load skills again.** Since 0.20 delegation runs in a task worker, which built
  its tools without `list_skills` and `activate_skill`, so a specialist listing them in `tools_allow`
  silently lost them. The worker now attaches both, scoped by the agent's `tools_allow`/`tools_deny`
  like every other tool; the default worker gets them too. `install_skill` stays with the main agent.
- **Skill instructions come back inline.** `activate_skill` results spill to a file only past 64,000
  characters instead of the general 8,000: a 16 KB skill used to arrive as a file pointer, and the agent
  spent its tool calls reading it back.
- **Task workers get `wait`.** A specialist listing it in `tools_allow` silently lost it, as with skills.
  A specialist scoped with `tools_deny` now gets `wait`, `list_skills` and `activate_skill` unless it
  denies them.

### Changed

- **`spawn_task` only takes a timeout as a budget.** `max_steps` and `max_tool_calls` are gone from the
  tool: the main agent set them too tight (a browser task capped at 10 calls failed half-way). Workers are
  bounded by the timeout and by `[tasks] worker_max_steps` / `worker_max_tool_calls`, unlimited by default.

## [0.21.0] - 2026-09-22

### Added

- **Search and infinite scroll on the web pages.** `/history`, `/memory` and `/scheduled` each get a
  search box, and every list loads the next page as you scroll, with a plain "older" link still there
  without JavaScript. History search is full-text (SQLite FTS5) over message content, across all
  conversations on the index — with a match count per conversation — or within one conversation; session
  ids match too. Memory search reuses the key-value store's existing FTS5 ranking; scheduled prompts
  match their text ignoring the case of ASCII letters, and accented text matches as typed. History pages by cursor, so new messages arriving while you
  scroll cannot shift or repeat a page; memory and scheduled keep offsets, since relevance ranking and a
  recurring job's moving `run_at` have no stable key. A conversation now reads newest first.
- **`/chat` loads older messages as you scroll up.** The WebSocket sends the latest 50 messages instead
  of 200, and asks for the next 50 when you reach the top, keeping your scroll position. A reconnect
  replaces the conversation instead of appending a second copy of it.
- **Icons in the web menu.** Every navigation entry shows a Lucide icon. `mb.add_page()` takes
  `icon=` (a name from https://lucide.dev/icons, default `file`), so an extension's page picks its own.

### Changed

- **FTS5 searches quote each term.** Input such as `web:1` or `foo-bar` used to be parsed as FTS5 syntax
  — a column filter, an operator — and the error switched key-value memory search to `LIKE` for the rest
  of the process. Each term is now searched as text, and terms with no letter or digit (a lone `-`) are
  dropped instead of making an AND search match nothing.
- **`MemoryBackend.list_sessions()` is paged.** It takes `query`, `cursor` and `limit` and returns a
  `SessionPage`; `get_history_page()` is new. A custom backend needs both. `ExtensionContext.pages`
  entries are `(path, label, icon)` triples.
- **Web paging parameters are validated.** A non-integer, negative or out-of-range `offset` on
  `/memory` and `/scheduled` answers 400; a negative one used to be treated as 0 and a huge one as a
  server error. Edits, deletes and cancels there return to the first page.
- **Static assets are served gzip-compressed** when the browser accepts it, so the vendored Lucide and
  Alpine bundles download at about a fifth of their size (655 KB → 120 KB, 103 KB → 24 KB). Pages are
  left uncompressed: they carry CSRF and socket tokens next to reflected input like the search query,
  the combination a BREACH-style attack needs.

### Fixed

- **The desktop menu no longer slides in after the page draws.** The sidebar started hidden and the
  script opened it after first paint, shifting every page to the right. The CSS now sets the default per
  screen size, and the page stays hidden until its icons are drawn, instead of popping them in.
  Crossing that size — a rotated tablet, a resized window — returns the menu to its default there
  instead of leaving it inverted.
- **`/chat` no longer flashes hidden controls while loading.** "Thinking…", the recording notice and the
  upload controls showed until Alpine started.
- **The delete and cancel confirmations on `/memory` and `/scheduled` open again.** Their inline script
  was blocked by the page's Content Security Policy, so the buttons did nothing.

## [0.20.0] - 2026-09-22

### Added

- **Delegation can pick its provider, model and reasoning effort at call time.** `spawn_task` accepts
  optional `model_provider`, `model` and `reasoning_effort`, so the main agent can run a specialist on
  another configured provider for one task — a `chatgpt_codex` orchestrator delegating to a subagent on
  an OpenCode Go model, for example — without editing `agents/*.md` or restarting. `fetch_agent_info`
  now also returns the agent's own defaults and the providers that have credentials configured; anything
  else is refused with `provider_not_available` instead of falling through to the echo fallback. A
  retargeted task re-derives its context window and output cap from the target model, so mid-run
  compaction stays armed. The target is resolved the way `create_for_agent` resolves it — override,
  then the agent's own value, then `[llm]` — so an agent whose frontmatter names no provider, and a
  task with no `agent_name` at all, resolve against the model they actually run on instead of
  against `None`. Both numbers travel in the task payload, because the worker is a cold subprocess
  whose limits cache would need a full catalog download to work them out.
- **`chatgpt_codex` is only advertised with loadable OAuth credentials.** `available_providers()`
  treated any section with that `api_format` as usable, so an empty `[providers.chatgpt_codex]`
  passed the credential gate and queued work that failed only once the worker built the client. The
  configured (or default) auth path is now read through the existing credential loader, and a
  missing, unreadable or uninstallable one drops the provider from the roster like any other.
- **Named provider sections.** `[providers.<name>]` accepts `api_format` (`openai`, `openai_responses`,
  `openrouter`, `claude`, `google`, `chatgpt_codex`), so a section name can be anything and several
  endpoints of the same API can coexist — `[providers.opencode_go]` next to `[providers.zai]`. A section
  whose name is not itself an API format must declare one, instead of silently resolving to the OpenAI
  Chat Completions client. The new `models` list is advisory: it is what the main agent is offered to
  choose from.
- **`minibot configure` sets up several providers at once.** The provider step is a multiselect: each
  chosen target is written as its own `[providers.<name>]` section with `api_format`, key, base URL and a
  `models` roster picked from the endpoint's own `/models` list, and a final question chooses which one
  the main agent runs on — so delegation to another provider is configurable rather than hand-written. A
  target an older wizard had parked in a format-named section (z.ai inside `[providers.openai]`) is moved
  into its own section. Model lists longer than 25 entries get a search prompt with completion before the
  picker opens.

### Removed

- **`invoke_agent` is gone; `spawn_task` is the only way to delegate.** The two tools had grown into two
  full implementations of the same thing — tool scoping, initial state, prompt cache key, compactor,
  attachment handling — and `spawn_task` was already the superset: it takes per-call `timeout_seconds`,
  `max_steps` and `max_tool_calls`, reports progress, persists its result for `get_task`/`list_tasks`,
  can be cancelled, retries a rate-limited provider, runs in its own process, and can run a general
  worker with no `agent_name` at all. The one thing it does not do is return the answer inside the turn.

  **This changes what delegation means.** `spawn_task` acknowledges with a `task_id` and ends the turn;
  the specialist's answer arrives as a later message on the same conversation. The main agent can no
  longer fold a specialist's reply into its own response. `[tasks].enabled` therefore now defaults to
  `true` — the SQLite backend needs no broker and no extra — because with it off there is no delegation
  at all, and the specialist roster is dropped from the system prompt along with it.

  An agent's `timeout_seconds` keeps working: it is the default when a `spawn_task` call names none,
  capped by `[tasks].worker_timeout_seconds`. Two `[orchestration]` keys are retired with the tool that
  read them, `default_timeout_seconds` and `delegated_tool_call_policy` (and with the latter, the rule
  that a delegated agent must call at least one tool). A config that still declares them is accepted and
  ignores them. Response metadata loses `agent_trace` and `delegation_fallback_used`, which only ever
  described an in-turn delegation.

### Fixed

- **Specialist agents could not see any extension tool.** `build_enabled_tools` built the delegation tool
  before appending the extension tools, and the delegate copies the list it is handed, so every specialist
  was scoped against core tools alone — no `bash`, `filesystem`, `current_datetime`, `http_request`,
  `python_execute`, memory, graph, rag or scheduler — whatever its `tools_allow`/`tools_deny` said. An
  agent that needs `bash`, such as a playwright-cli specialist, could not work at all.
- **Reasoning replay no longer breaks strict providers.** The assistant's thinking text was echoed back
  on the next request as `reasoning`, which Fireworks rejects with HTTP 400 ("Extra inputs are not
  permitted"), killing a tool loop on its first step. The text now goes back under the key it arrived
  with — `reasoning_content` for DeepSeek and Kimi thinking-mode loops — and bare `reasoning` only for
  OpenRouter, the one target that reads it. `reasoning_details` is replayed as before, since the
  Responses API rebuilds its `rs_` item from it.

## [0.19.0] - 2026-09-21

### Added

- **The browser chat.** The optional HTTP server now serves an authenticated `/chat` page backed by a
  token-protected same-origin WebSocket channel. It shares the `web:1` conversation session with the
  other channels, so history, tools and model changes stay consistent, and it renders assistant Markdown
  safely. The page builds on vendored Alpine.js and Lucide assets rather than a CDN. The WebSocket
  authenticates its per-boot token through `Sec-WebSocket-Protocol`, not a URL query parameter.
- **Image and audio attachments in the browser chat.** A session can upload images — validated by magic
  bytes — and audio — validated by duration with `ffprobe` — which are stored temporarily under
  `uploads/temp/web`. The composer offers a file picker, drag-and-drop, paste and microphone recording,
  with previews before sending. Uploads require `[tools.file_storage] enabled`; audio also requires
  automatic transcription. `chat_upload_*` bounds attachment count, per-file and total size, and
  completed uploads are cleaned up after `chat_upload_retention_hours`.
- **Live tool activity in the web chat.** The authenticated `/chat` UI lists each tool invocation of the
  running turn and updates it from `started` to `completed`/`failed`, driven by `ToolCallEvent`. The tool
  name is forwarded; the redacted `detail` and `error` stay server-side. `ToolCallEvent` gains a `call_id`
  that pairs a call's lifecycle phases.
- `minibot configure` asks whether to enable `[tools.skills] install` when skills are selected, and
  whether to run the HTTP server (dashboard and browser chat), asking for a bind host, port and — when
  binding beyond loopback — a bearer token or basic credentials.

### Changed

- **`/static` caching follows the environment.** Assets are served with `Cache-Control: no-store` when
  `[runtime].environment` is `development` or `debug`, and with normal caching otherwise. The environment
  choices are defined once and shared by the configurator and the HTTP server so the two cannot drift.
- Bumped the indirect `anyio` dependency from 4.13.0 to 4.14.2.

### Fixed

- The documentation site now emits `og:description`, serves a favicon, and gives the home page a
  descriptive title and an install call to action.

## [0.18.0] - 2026-09-18

### Added

- **`install_skill` — a Python `npx skills add`.** With `[tools.skills] install = true`, the agent can preview and install published skills from `owner/repo`, `owner/repo@skill`, GitHub tree/blob URLs, or `.zip`/`.tar.gz`/`SKILL.md` URLs, without Node.js or `[tools.bash]`. Each candidate is validated with the runtime's own parser, installed into `write_path`, and recorded in a `skills-lock.json` in the npm `skills` format. The bundled `install-skill` skill has the agent show a preview and ask for confirmation before installing from a source the user did not name. The preview carries the skill's `hash` and the start of its instructions, and an install must pass that `hash` back as `expected_hash`, so a source that changed after the preview is refused. A skill that would override one of the same name from another location is reported as `existing` and needs `force`. Off by default, and the bundled skill stays hidden while it is off.
- **Skills can declare `compatibility`.** `activate_skill` returns it, and its description tells the model to report a missing tool and stop rather than imitate it with another one.

### Changed

- **`[tools.skills] write_path` defaults to `~/.minibot/skills`** (was `./.minibot/skills`), so created and installed skills follow the single user rather than the working directory. Docker Compose already mounts `~/.minibot`.
- **The skill `enabled` frontmatter field is gone.** A skill is on while its directory is in a discovery path; bundled skills are switched off with `native_disabled`. An existing `enabled:` line is ignored, so `enabled: false` skills now load: delete or move them to turn them off.
- Invalid skills are logged once as `invalid skill, skipping` with the reason. A skill description above 300 characters is logged at info instead of warning.
- **The frontmatter parser reads block scalars and skips list items.** `description: |` or `>` used to parse as the literal `|` or `>`, and an unindented list such as `allowed-tools:` followed by `- Bash` made the whole skill invalid. Both now parse, which matters for skills installed from other authors.

## [0.17.0] - 2026-09-18

### Added

- **Delegated runs compact their own context.** `spawn_task` and `invoke_agent` can loop for dozens of tool-calling steps inside a single `AgentRuntime.run()`, and nothing was watching the context window along the way — one research task finished at 1,035k tokens against a 1,050k limit. The runtime now measures the provider's reported input tokens each step and, past `memory.context_ratio_before_compact` of the model's window, compacts the working transcript down to the system prompt, the original task, and a summary, then keeps going. It reuses the strategy `HistoryCompactionService` already applies between turns: the provider's native compaction endpoint when available, an LLM summary otherwise, and on failure it simply carries on uncompacted. The main chat turn is unaffected — it still compacts its persisted history between turns instead.

- **MiniBot now ships its own skills.** A fresh install discovered skills only from disk, so `[tools.skills]` looked empty until someone hand-authored one. Skills bundled inside the package now load from a third discovery tier, ranked below project- and user-level so writing a skill of the same name overrides a bundled one rather than colliding with it. The tier is deliberately independent of `[tools.skills] paths` — that setting *replaces* the discovery list, and a bundled tier living inside it would vanish the moment anyone configured `paths`. `native = false` turns the whole tier off; `native_disabled = ["name"]` drops individual skills. The first bundled skill is `create-skill`, which teaches the agent to author one: to build it from the conversation that just happened rather than from general knowledge, where skills go, how MiniBot's frontmatter parser differs from the agentskills.io spec, and why an empty body silently drops a skill.

- **The agent can find out where it may write a skill.** `list_skills` now returns `write_dir` (the new `[tools.skills] write_path`, added as the highest-priority discovery path so a skill written at runtime is found without a restart), `discovery_paths`, a `source` of `project`/`user`/`native` per skill, and `write_dir_access` — `filesystem` or `bash`, since the `filesystem` tool is confined to `[tools.file_storage] root_dir` and refuses paths outside it. Computing that once beats letting the model discover it by failing a tool call.

- **`.minibot/skills` is a recognized skill directory**, at both project and user level, alongside the existing `.agents/skills` and `.claude/skills`.

- **The agent knows which version it is running and which config file it loaded.** Both are now in the environment context alongside the working directory, using the path actually loaded — so `minibot console --config other.toml` reports that file, not the default. `minibot --version` prints the version from the CLI, which had no version flag before.

### Changed

- **`.claude/skills` is no longer scanned by default.** Skill discovery now looks in `.minibot/skills` and `.agents/skills` (project, then user) rather than borrowing another tool's directory, and `.minibot/skills` is new. If you keep skills in `~/.claude/skills`, add it to `[tools.skills] paths` — which also disables the other defaults, so list every directory you want. In a checkout where `.claude/skills` symlinks to `.agents/skills`, this also stops discovery walking the same tree twice and logging a collision for every skill.

- **A tool call that cannot succeed no longer kills the whole run.** Two identical tool failures used to abort immediately with `repeated_tool_failure`, throwing away everything produced so far — a background task doing RDAP lookups died 35 seconds in because it retried one hostname that does not resolve. An unreachable host is a finding to report, not a reason to lose the work: the runtime now tells the agent once that the call cannot succeed and to surface it in its final answer, then lets it carry on. `max_steps`, `max_tool_calls` and the timeout remain the ceilings, and the separate guard for genuinely stuck loops (identical calls producing identical outputs) still stops those.

### Fixed

- **`minibot.__version__` reported `0.1.0` no matter which release was installed.** Hardcoded and referenced nowhere else, it had drifted fifteen minor versions behind `pyproject.toml`. It now reads installed distribution metadata, falling back to `0.0.0`.

- Agent specs no longer lose `omit_temperature` (and now `context_limit`) when a task runs them through `spawn_task`; the field-by-field copy became a `dataclasses.replace`.

- **One failed Telegram send left the bot permanently mute.** `_publish_outgoing` consumed its subscription with an unguarded `async for`, and only `TelegramBadRequest` was caught around the actual send calls. Any other failure — a rate limit, a network blip mid-way through a chunked message — escaped and ended the loop, killing the task for the rest of the process's life: the daemon kept receiving messages and generating answers, and silently delivered none of them. It was invisible too, since the task is held on an attribute and asyncio never reports an unretrieved exception for it. Worse, that subscription is bounded and non-lossy, so once 128 events piled up in the orphaned queue every `EventBus.publish` would block forever and hang the daemon outright. Each event is now handled in isolation, the send paths catch everything, a dead loop is logged at ERROR, and the bus warns before blocking on a full queue. The console channel's identical loop got the same treatment.

- **Mid-run compaction resent the whole transcript it had just shrunk.** For providers chained through `previous_response_id`, the step right after a native compaction fell back to rendering the full local state (system prompt, task, summary) instead of the delta-only follow-up every other step in that mode sends — duplicating content the newly compacted response already held server-side, right when compaction exists specifically to cut tokens. It now sends the same minimal continuation nudge `build_continue_call_kwargs` already uses to resume a `previous_response_id` without replaying history.

- **`spawn_task` results rendered as raw Markdown on Telegram** (literal `**bold**`, `# headings`, `|table|` pipes instead of formatted text). The worker already resolved the right `kind` (markdown/html/text) through the same `extract_answer()` path a normal turn uses, but only kept the resolved text and dropped the kind; the task manager then built the outbound response with no `render`, which falls back to forced plain text. The worker now carries `render_kind`/`render_meta` through its result metadata, and the manager reattaches them.
## [0.16.0] - 2026-09-16

### Added

- **Optional built-in HTTP server** with an authenticated dashboard, conversation history, and memory/graph review pages.
- **Scheduled prompt and MCP server pages** in the built-in HTTP UI.
- **Extension system-prompt fragments**, including MCP server instructions when its tools are attached.

- **`${secret:NAME}` config references.** Any string value in `config.toml` can now read from the
  encrypted vault, so provider API keys, the Telegram bot token and anything else no longer have to
  sit in plain text next to a `bash` tool that can `cat` the file. Resolution happens in a second
  pass after `${ENV_VAR}` and after the vault is unlocked; `$${secret:NAME}` escapes a literal;
  `[vault]`'s own settings cannot use it; a reference without `[vault] enabled = true` fails at
  startup. Task workers receive the vault contents over the in-memory pipe so references resolve
  there too. `minibot configure` preserves references rather than resolving them. The typed
  `[[tools.mcp.servers]] auth_secret` field remains supported as the `Authorization: Bearer`
  shorthand; setting both on one server is now an error.

- **Encrypted credential vault** (`[vault]`, opt-in, needs the new `vault` extra). Secrets live in
  a single AES-256-GCM file whose key is derived from a password with scrypt and never touches
  disk or a subprocess environment. `minibot vault init|edit|list` manages it, ansible-vault
  style: `edit` decrypts into `$EDITOR` via a `0600` temp file and re-encrypts on exit.
  Secrets are destination-bound — `[[tools.mcp.servers]] auth_secret` names a vault entry that the
  MCP client sends as its own `Authorization` header. The LLM gets one new tool, `list_secrets`,
  which returns names only; there is no `get_secret` and no `secret://` reference it can write
  into a tool argument. The password is read from `[vault] password_file`, then
  `MINIBOT_VAULT_PASSWORD`, then an interactive prompt — the prompt being the recommended method.
  See `docs/security.rst` for the threat model and its limits.

### Fixed

- MCP tool schemas with `$ref` siblings no longer fail request validation.
- Memory and graph review pages now validate mutations and cap graph listings.
- Basic Auth rejects cross-site state-changing requests, and MCP errors redact resolved credentials.

- **Console TUI crashed when a link in the transcript was clicked.** `MarkdownViewer` resolves
  every href as a local file path, so an `https://` link from the assistant raised
  `FileNotFoundError: .../https:/example.com/...` and tore down the app. External links now open
  in the browser and everything else is ignored — the transcript is a chat log, not a document
  browser, so navigating away was never wanted.

### Changed

- **`tools.bash.pass_parent_env` now defaults to `false`**, matching `tools.python_exec`. The `bash`
  tool previously inherited the daemon's entire process environment, so any `${ENV_VAR}` secret used
  in `config.toml` (`GITHUB_TOKEN`, MCP header tokens, database URLs) was retrievable by the LLM with
  a single `env` call. Only keys listed in `env_allowlist` (`PATH`, `HOME`, `USER`, `LANG`, `LC_ALL`,
  `SHELL` by default) are forwarded now. Configs that omit the key will see commands lose variables
  they used to inherit — add the ones you need to `env_allowlist`, or set `pass_parent_env = true`
  explicitly to keep the old behavior.

## [0.15.0] - 2026-09-13

### Added

- **Configuration environment expansion.** Any string value in `config.toml` can now reference
  process environment variables with `${NAME}`, including nested tables and lists. Missing variables
  fail configuration loading with their path, `$${NAME}` preserves a literal reference, and
  `minibot configure` retains existing references while using resolved credentials for model discovery.

## [0.14.3] - 2026-09-13

### Fixed

- `chatgpt_codex` requests with an attached image (or any multi-part message) no longer fail with an
  HTTP 400 from the Responses API. The provider was missing from the media-input mode mapping, so
  text parts serialized as `text` instead of `input_text` once an image part was present.

## [0.14.2] - 2026-09-13

### Changed

- `llm-async` upgraded to 0.5.3, which carries the Responses API reasoning replay upstream.

### Fixed

- Responses API full-history tool follow-ups now replay the required reasoning items before function calls.

## [0.14.1] - 2026-09-13

### Changed

- Package metadata now identifies MiniBot as beta software and supports Python 3.14.

## [0.14.0] - 2026-09-13

### Added

- **ChatGPT Codex subscription provider** (#67). Use a ChatGPT Codex subscription as the LLM backend
  without an API key: authenticate with `minibot codex login` (including a device-code flow for headless
  hosts), select it from `minibot configure`, and configure `provider = "chatgpt_codex"`. Model
  capabilities are fetched from Codex, and Docker preserves OAuth credentials across restarts.
- **Richer Telegram conversations** (#66). MiniBot now supplies reply/quoted-message context to the model,
  replies in Telegram threads, sends a typing indicator while a turn is active, and uses Telegram rich
  messages when possible with a plain-text fallback.
- **OpenRouter app attribution.** OpenRouter requests now identify MiniBot by default; set
  `[llm.openrouter].attribution_enabled = false` to disable those headers.

### Fixed

- Responses API tool loops in full-history mode no longer drop tool outputs, and stateless providers such
  as ChatGPT Codex no longer rely on `previous_response_id` continuity.

## [0.13.0] - 2026-09-12

### Added

- **Interactive console TUI.** `minibot console` now opens a Textual app: a markdown transcript with a
  multiline prompt pinned to the bottom. Enter sends, `Ctrl+J` inserts a newline, `Ctrl+T` toggles
  model thinking, `Ctrl+C`/`Ctrl+Q` quit. The previous prompt loop is still available behind
  `--plain`, and `--once` is unchanged. Recent history for the console session is loaded into the
  transcript at startup, and turns go through the same dispatcher pipeline as before.
- **Reasoning capture for Responses providers.** `[llm].reasoning_summary` (`"auto"`/`"concise"`/
  `"detailed"`) asks the model for a plaintext reasoning summary alongside `reasoning_effort`, and
  the reasoning returned on a raw Responses payload is extracted per assistant message and exposed
  to channels as response metadata (`reasoning`). This is the only way to see thinking from
  providers that return reasoning as an encrypted item plus summary, and it is what the console TUI
  renders behind `Ctrl+T`.
- Reasoning is persisted with the message it belongs to: a nullable `messages.reasoning` column, a
  `MemoryEntry.reasoning` field, and an optional `reasoning=` argument on
  `MemoryBackend.append_history`. Existing SQLite databases are migrated in place on startup
  (`ALTER TABLE messages ADD COLUMN reasoning TEXT` when the column is missing).
- Durable background tasks now use execution leases with token fencing: expired SQLite and redelivered
  RabbitMQ tasks are recovered at least once, stale workers cannot overwrite newer attempts, and terminal
  task records are purged by a dedicated retention service.
- **Durable task results and retrieval** (#60). Terminal tasks persist their result — reply text,
  attachments, metadata and a typed `stop_reason` — alongside step-level progress and a compact
  `task_events` history, and the new `get_task` tool reads one record (with optional events) by
  `task_id`. `list_tasks` gained `status`/`limit` filters and now reads persisted records instead of
  only live process state, task statuses gained `running`, `retrying`, `cancelled` and `timed_out`,
  and cancelling a persisted row that is no longer active marks it cancelled through the store.
- **Per-task execution limits.** `spawn_task` accepts `timeout_seconds`, `max_steps` and
  `max_tool_calls`, each bounded by the new `[tasks].worker_max_steps` / `worker_max_tool_calls`
  ceilings (a positive integer or `"unlimited"`, the default). Hitting a limit stops the worker with a
  typed `stop_reason` (`max_steps`, `max_tool_calls`, `timeout`, etc.) instead of an opaque failure.
- **Reasoning capture beyond Responses providers, and live thinking events.** Reasoning returned
  beside `content` under `reasoning` or `reasoning_content` is now collected and persisted, and a flat
  `reasoning_effort` is sent to plain `/chat/completions` targets. A new `ReasoningEvent` is emitted
  as soon as one provider step returns reasoning, before the turn finishes, so a channel can render
  thinking while it is still running; the console TUI renders it live along with a redacted one-line
  notice per tool call.

### Changed

- **Task defaults raised.** `[tasks].worker_timeout_seconds` 60 → 1800,
  `[tasks.sqlite].lease_timeout_seconds` 300 → 2100 (now sized to the worker timeout plus a supervisor
  grace), and `done_retention_seconds` 86400 → 2592000 (30 days) for terminal rows and their compact
  event history. Existing SQLite task databases are migrated in place on startup, and
  `config.example.toml` / `config.yolo.toml` are aligned (`config.yolo.toml` also sets
  `reasoning_summary = "detailed"`).
- `ToolCallEvent` carries a pre-redacted `detail` string instead of `argument_keys`, built by
  `minibot/shared/tool_call_display.py` before the event is published so raw argument values (which can
  hold credentials) never cross the event-bus boundary. Extension subscribers reading `argument_keys`
  must switch to `detail`.
- Task worker rate-limit retries are now detected from a typed `ProviderHTTPError` with status 429
  instead of matching on error text, and use a fixed 30s delay.
- The audio-transcription model is loaded lazily on first transcription, in a worker thread, instead
  of at tool construction.
- `textual` is now the direct console dependency; `rich` (still used by the plain console and pulled
  in transitively by `textual`) is no longer declared directly.
- `LLMClient.provider_capability_hints()` returns a tuple instead of a list.

### Fixed

- **`bash` and `python_execute` hung forever when a command left a child holding the output pipes**
  (#62). `communicate()` waits for pipe EOF, not just process exit, so a backgrounded child that
  inherited stdout/stderr kept the call pending after the shell itself exited — a task blocked this
  way for 569s until the runtime timeout, orphaning the shell, an http server and a
  Playwright/Chromium tree. Two defects made it unrecoverable: `_terminate_process` skipped
  `killpg` whenever the direct child already had a returncode (the process holding the pipes was in
  that same group), and the drain that followed had no timeout. Both tools now share
  `minibot.shared.subprocess_utils`, which always signals the group, bounds the post-kill drain, and
  also kills the group on cancellation so a cancelled turn or task no longer leaks processes. The
  `bash` description gained the `setsid cmd >log 2>&1 </dev/null &` pattern for long-lived
  processes, since redirecting inside a backgrounded compound command leaves the subshell holding
  the descriptors.
- A turn that handed its work to a background task is no longer replayed as a pending turn after a
  restart: `pending_turns` gains a `task_handoff_completed` flag, set when `spawn_task` enqueues, and
  `list_pending` skips those rows. Existing tables are migrated in place.

## [0.12.0] - 2026-09-12

### Added

- **RAG now has a pluggable vector backend, and SQLite is the default.** `[tools.rag].backend`
  selects `"sqlite"` (new) or `"qdrant"`, mirroring how `[tasks].backend` picks between SQLite and
  RabbitMQ. The SQLite backend keeps vectors in a local file (`sqlite_url`, default
  `./data/rag.db`), so enabling RAG no longer requires running a vector database. Scope filters
  (`user_id`/`agent_id`/`chat_id`/`document_id`/`filename`) run in SQL before scoring and the
  similarity scan is exact, which suits filtered single-tenant corpora; Qdrant remains the option
  for corpora large enough to need an approximate index. Both live behind the new
  `core/vectors.py::VectorStore` protocol. `minibot configure` asks which backend to use when RAG is
  enabled, then prompts only for that backend's location (`sqlite_url` or `qdrant_url`).
- Startup warns when `tools.rag.backend` resolves to the `"sqlite"` default while `qdrant_url` is
  customized — the shape of a config written before `backend` existed, which would otherwise start
  against an empty local store without failing.
- **Relation graph tool** (#54), opt-in through `[extensions] modules` plus the new `graph` extra.
  Facts that name two things are stored as edges in SQLite and traversed with `networkx`, so
  "my sister lives in Madrid" becomes `person:sister --lives_in--> city:madrid` instead of another
  memory blob. A `policies/graph.md` prompt fragment tells the model when to reach for it over
  `memory`, and `docs/graph.rst` covers setup. Registered from `[extensions] modules` rather than
  the bundled list specifically so it also reaches task workers.
- **Lazy MCP tool discovery** (#56). `[tools.mcp].mode = "lazy"` stops the daemon from fetching
  every configured server's catalog at startup, fetching on first use instead and caching for
  `catalog_cache_ttl_seconds` (default 60). `mode = "bridge"` keeps the previous eager behavior.
- `minibot-dev` agent skill (#57): an orientation and change-routing guide for working on MiniBot
  itself — layer map, per-extension-point wiring chains, the two system-prompt mechanisms, and the
  project invariants that are not visible in the file tree. `CONTRIBUTING.md` added alongside it.

### Changed

- Tool descriptions now live beside the module that builds the tool (`minibot/llm/tools/graph.txt`
  next to `graph.py`) instead of in a central `minibot/llm/tools/descriptions/` package, and
  `load_tool_description` takes a `package` argument so a tool moved out of core keeps its
  description. Internal refactor; the description text and every tool are unchanged.
- **Breaking:** `[tools.rag].backend` defaults to `"sqlite"`. An existing deployment using Qdrant
  must add `backend = "qdrant"` to `[tools.rag]` in `config.toml`; otherwise RAG starts against an
  empty local store. There is no automatic migration — documents are reindexed from the managed
  file workspace. The `minibot-qdrant` service in `docker-compose.yml` is now commented out, like
  `minibot-rabbitmq`; uncomment it when using that backend.
- `numpy` joins the `rag` extra (the SQLite backend's similarity scan). It was already installed in
  practice as a sentence-transformers dependency, but was undeclared.
- **Breaking: one owner, many chat sessions** (#58). `[runtime].owner_id` replaces
  `[tools.kv_memory].default_owner_id`, which despite its location owned the relation graph,
  scheduled jobs and the RAG corpus as well as key/value memory, and applied even when that tool
  was disabled. Move the value; the name is all that changes. The old key is **rejected at load
  time** with a message naming the new one, rather than ignored — silently falling back to the
  default would have orphaned a customized owner's data.
  MiniBot assists exactly one person, so ownership is now a constant of the deployment: it is read
  once from config and never derived from a message, a task payload or any caller-supplied field,
  on any entrypoint. Sessions are chat sessions (`channel` + `chat_id`); a channel's `user_id` is
  authorization and audit context only and is no longer part of the session key. Session IDs are
  stored directly as `channel:chat_id`; histories created with earlier hashed identifiers are not
  migrated. Multi-user or multi-tenant
  isolation stays out of scope — it would need its own identity model in an opt-in extension.
- Dependency bumps across the pip group (#55).
- `aiogram` is updated from 3.27.0 to 3.31.0 and optional `aiohttp` from 3.13.5 to 3.14.3.

### Fixed

- **A `spawn_task` worker wrote long-term data under the wrong owner** (#58). It derived the owner
  from the task's `user_id` and never read config at all, so a worker used the channel's sender id
  while the main agent used `"primary"`. The relation graph is reachable from workers by design and
  every graph query filters on `owner_id`, so edges a task recorded were invisible to the main
  agent — silently, because the owner check was satisfied by either value. Key/value memory, RAG
  and the scheduler escaped it only because they do not load in worker processes. Anyone who ran
  the graph tool together with `spawn_task` can reclaim those rows with
  `UPDATE graph_edges SET owner_id = '<owner_id>' WHERE owner_id = '<sender id>'`.

## [0.11.0] - 2026-09-10

### Changed

- **Optional dependencies are now actually optional.** `aiogram` + `telegramify-markdown` and
  `pypdf` moved out of the core dependency set into the new `telegram` and `rag` extras; the bundled
  extensions that need them now import them lazily, after their config gate. A daemon that never
  enables the Telegram channel no longer needs aiogram installed, and RAG works without pypdf (PDF
  ingestion reports the missing extra). `pip install "minibot[telegram,rag]"` restores the previous
  install surface. `selectolax` (compact HTML rendering in `http_request`) stays a core dependency,
  but is now imported lazily on first HTML compaction so a disabled HTTP tool never loads it.
- **Breaking:** the `mcp` extra is gone: nothing at runtime imports the `mcp` package — the MCP
  client is a self-contained JSON-RPC implementation. Only the test fixtures use it, so `mcp` is
  now a dev dependency. `pip install "minibot[mcp]"` still works (pip warns about the unknown
  extra), but `poetry install --extras mcp` now fails.
- Two internal behavior changes ride along: `html_compact` skips tagless nodes instead of raising
  `TypeError`, and the RAG reranker wraps non-numeric model scores in a `RuntimeError` instead of
  leaking `TypeError`/`ValueError`.

## [0.10.0] - 2026-09-10

### Added

- **Python extension system.** `[extensions] modules` names importable modules, each exposing a
  `register(mb)` that contributes LLM tools, subscribes to internal events, and registers
  long-running services. Resolved by normal Python import, so pip-installed packages and local
  one-file modules on `PYTHONPATH` both work. `[extensions.config.<module>]` carries a free-form
  settings slice per module, reaching the extension as `mb.config`; `Settings` keeps
  `extra="forbid"` everywhere else. See `examples/minibot_ext_demo.py` and `examples/README.md`.
- Extension load failures are fatal by design: a module that cannot be imported, defines no
  `register`, or whose `register` raises stops startup naming the module. A handler that raises at
  runtime is logged and its subscription survives.
- **Turn and tool lifecycle events**, useful on their own for observability: `TurnStartedEvent`,
  `TurnCompletedEvent`, `TurnFailedEvent`, and a single `ToolCallEvent` carrying
  `phase = "started" | "completed" | "failed"`. Tool events are emitted by a wrapper
  (`minibot/llm/tools/tool_events.py`) applied in `build_enabled_tools`, so the three tool-execution
  call sites are untouched and extension tools get emission for free. Payloads carry argument *keys*
  only, never values or results. `ToolContext.turn_id` correlates a tool call to its turn.
- `EventBus.subscribe(types=...)` filters at subscription time, so an event never occupies a slot in
  a queue that does not want it; `None` still means receive-everything. `lossy=True` drops with a
  warning on a full queue instead of applying back-pressure — core subscribers stay blocking, only
  extensions are lossy, so a slow third-party handler can no longer stall the bus.
- **Bundled extensions are grouped by role** under `minibot/extensions/{channels,integrations,
  services,tools}`. Telegram, RAG, MCP, RabbitMQ, scheduler, SQLite tasks, and optional tool groups
  now use the same `register(mb)` API as third parties; their adapter and LLM-tool implementations
  remain in their existing layers.
- Task workers now load extension tools with `entrypoint="worker"`. Bundled registrations preserve
  the worker's restricted tool set; services and subscriptions do not start in worker processes.
- `@mb.tool` and `@mb.on(EventType)` decorator forms for extensions. `@mb.tool` derives the tool
  name from the function, the description from its docstring, and the JSON schema from the first
  argument's pydantic model, and hands the handler a validated model instead of a raw payload — a
  bad call reaches the model as `error_code: "invalid_tool_arguments"` so it can correct and retry.
  The explicit `mb.add_tool(ToolBinding(...))` and `mb.on(EventType, handler)` forms are unchanged
  and remain the escape hatch for hand-written schemas or non-identifier tool names.
- `pytest-timeout` as a dev dependency, applied to the event-bus, dispatcher and extension tests
  that can hang.

### Changed

- `[channels.<name>]` sections other than `telegram` are no longer silently validated *as* a
  Telegram config with every key dropped. `Settings.channels` is now a `ChannelsConfig` model:
  `telegram` stays validated, anything else is kept verbatim for the channel extension that owns it
  (`settings.channels.section("slack")`). Config files are unaffected — the TOML shape is identical,
  only the Python accessor changes from `settings.channels["telegram"]` to
  `settings.channels.telegram`.
- `minibot/app/daemon.py` and `minibot.app.console` no longer wire scheduler or task consumers by
  name. Bundled services own their startup/shutdown through the extension registry; the core tool
  factory now assembles only chat memory, calculator, skills, delegation, and extension bindings.

### Fixed

- OpenCode Go endpoints are detected from their base URL and skip the unsupported `/responses/compact` request, falling back directly to summary compaction.
- Agent-runtime `input_tokens` now reach session compaction, so repeated tool-loop calls count toward cost telemetry without triggering premature history compaction.
- Shutdown could deadlock: `EventSubscription.close()` and `EventBus.stop()` both used a blocking
  `put` for the stop sentinel, which never completes on a full queue — exactly the state a stalled
  subscriber leaves behind. The sentinel now evicts to make room.
- `EventSubscription.__aiter__` called `task_done()` only after the consumer resumed, so a
  subscriber that `break`s left the count unbalanced.

## [0.9.0] - 2026-09-09

### Fixed

- `minibot` on a fresh `pip install minibot` failed with `system_prompt_file configured but file
  not found: ./prompts/main_agent_system.md`. `[llm].system_prompt_file` and `prompts_dir` default
  to repo-relative `./prompts/...` paths that only existed in a git checkout. `prompts/**/*.md` is
  now shipped in the wheel/sdist, and `minibot configure` seeds a `prompts/` directory next to the
  config file it writes (skipped if one already exists there).

## [0.8.0] - 2026-09-08

### Added

- README "Quick start" section covering `pip install`, extras, `minibot configure`, and a Docker/
  `docker-compose` path.
- `minibot configure` now prompts for the task queue backend (`sqlite`/`rabbitmq`) when the tasks
  tool is enabled, instead of leaving `[tasks].backend` unset.

### Changed

- `[tasks].backend` now defaults to `sqlite` in `config.example.toml` and `config.yolo.toml`,
  since it needs no broker; `docker-compose.yml`'s `minibot-rabbitmq` service (and its
  `depends_on` entry) is commented out and only needed if you switch back to the rabbitmq backend.

### Fixed

- `minibot configure` on a fresh `pip install minibot` failed with `No such file or directory:
  .../site-packages/config.example.toml`. `config.example.toml` and `config.yolo.toml` were never
  shipped in the wheel/sdist, only referenced by a repo-root-relative path that happened to also
  resolve (but dangle) inside an installed package. Both files are now included via
  `pyproject.toml`'s `include` list, the same mechanism already used for the tool description
  `.txt` files.

## [0.7.0] - 2026-09-08

### Added

- SQLite task backend, selected with `[tasks].backend = "sqlite"`: a durable local queue with leasing,
  redelivery and retention, so async tasks no longer require running RabbitMQ. A task interrupted by a
  crash resumes on its own once the lease expires — the broker path could not do that. Configured
  under `[tasks.sqlite]`; `docker-compose.yml`'s RabbitMQ service is now optional.
- `core/tasks.py` defines a `TaskProducer` seam with two implementations, so `llm/tools/tasks.py` no
  longer imports `aio_pika`. The task tools now work without the `rabbitmq` extra installed.
- `lease_rows()` in `adapters/sqlalchemy_utils.py`, shared by the scheduler store and the new task
  store instead of duplicating the claim loop. Its conditional-`UPDATE` rowcount check is what makes a
  lease exclusive between concurrent leasers.
- `[tasks]` validator: on the sqlite backend `sqlite.lease_timeout_seconds` must exceed
  `worker_timeout_seconds`, otherwise a still-running task's lease expires and a second worker picks
  up the same row, running it twice and replying twice.

### Changed

- **Breaking, and silent.** Task settings moved from `[tools.tasks]` + `[rabbitmq]` into a single
  top-level `[tasks]` section (`enabled`, `backend`, `worker_timeout_seconds`,
  `max_concurrent_workers`), mirroring how `[scheduler.prompts]` already gates both its service and
  its tools. `[rabbitmq]` keeps only broker fields. Because only `Settings` sets `extra="forbid"`, a
  stale `[tools.tasks]` / `[rabbitmq].enabled` is **ignored rather than rejected** — and with no
  `[tasks]` section `enabled` defaults to `false`, so an unmigrated config boots clean with the task
  system silently switched off. Add `[tasks]` when upgrading.
- `adapters/tasks/worker.py` reads `settings.tasks.worker_timeout_seconds` instead of reaching into
  `settings.rabbitmq` — the worker is backend-agnostic and would otherwise have read the wrong field
  under the sqlite backend.
- `aiopipe` moved out of the `rabbitmq` extra into the core dependencies; it is the generic worker's
  IPC, used by both backends.

### Fixed

- `minibot console` never started a task consumer, so `spawn_task` there enqueued rows that nothing
  would ever run. It now builds the same consumer the daemon does.

## [0.6.0] - 2026-09-06

### Added

- `timeout_seconds` agent frontmatter field: a per-agent wall-clock budget overriding `orchestration.default_timeout_seconds`, so a long-running research agent no longer shares one global timeout with agents that answer in seconds.
- A delegated agent that times out now reports the work it completed before the cut (its last assistant messages and tool results) instead of a bare "timed out" with `total_tokens=0`. `AgentRuntime.run` mutates its state in place, so the transcript survives the `TimeoutError`; the tool-call retry path is tracked so the salvage covers it too.
- `ToolInputError` (`minibot/shared/errors.py`): a `ValueError` subclass carrying a structured `error_code`, so the tool executor classifies a failure from a typed field instead of matching on message text.

### Changed

- `[tools.tool_output_spill].exclude_tools` no longer excludes `bash`. `http_request` stays excluded because it runs a spill of its own and `pre_response` because it is signalling; `bash` had neither, only a 128KB inline truncation — and since `bash` is how a browser CLI runs, one oversized snapshot then rode along in the context of every later step of a tool loop. Measured on one prospecting sweep, the same task with the same tool-call count went from 1,448,896 tokens to 572,286, and the per-step peak from 111.7k to 44.8k.
- `[tools.skills].preload_catalog` now defaults to `true`. With it off the prompt only told the model to call `list_skills`, so it could not tell whether a relevant skill existed — while the specialist roster *is* embedded in the prompt with descriptions. Faced with that asymmetry the model delegated to a specialist for work a skill covered.
- `minibot configure` now derives `main_responses_state_mode` / `agent_responses_state_mode` from the selected provider (`previous_response_id` for `openai_responses`, which keeps turn state server-side; `full_messages` for stateless Chat Completions), and sets `preload_catalog` when skills are enabled.
- `resolve_existing_file` and `resolve_dir` (`minibot/adapters/files/local_storage.py`) now raise `ToolInputError` naming the offending path and the next step, with `file_not_found` / `path_is_not_a_file` / `folder_not_found` codes, instead of a bare `ValueError("file does not exist")`. Both sit on the path every file tool routes through, so a model that hit one no longer retries the identical call until a guardrail stops it.
- `aiosonic` is now locked at `1.0.6`, fixing the bare `AssertionError` raised when an HTTP status-line header has no reason phrase.
- `config.example.toml` and `config.yolo.toml` aligned with the two defaults above; `config.yolo.toml` previously carried neither section.
- `omit_temperature` and `timeout_seconds` agent frontmatter fields documented in `docs/agents.rst` and `ARCHITECTURE.md`.

### Fixed

- `http_request` returned `{"error": str(exc)}`, which is the empty string for a bare `AssertionError`, leaving the model with no reason for the failure. It now returns `ok`, `error_code`, the URL and a failure signature — and because the payload previously lacked `ok: False` it did not match the tool contract, so the repeated-failure guardrail never applied to it and an agent could retry a broken URL indefinitely.
- `test_bash_truncates_output_when_over_limit` shelled out to `python`, which is not a binary on systems shipping only `python3`; there it got exit 127 and failed on an unrelated truncation assertion. It now runs `sys.executable`.

## [0.5.0] - 2026-09-05

### Added

- `minibot configure`: an interactive terminal wizard (`minibot/adapters/config/configurator.py`) that creates or updates `config.toml`, covering runtime (log level/environment), Telegram (bot token, allowed chat/user IDs), LLM provider/model/API key (with `openai`, `openai_responses`, xAI, z.ai GLM Coding Plan, and OpenCode Zen/Go presets), and tool enablement, using arrow-key single- and multi-select prompts. New files start from the `example` or `yolo` config template; secrets are entered hidden and the target file is backed up before being overwritten.
- The configurator's model prompt fetches the live model list from the chosen provider's `/models` endpoint (working unauthenticated when no API key is set yet) and offers arrow-key selection, falling back to manual entry if the endpoint can't be listed.
- New `tomlkit` and `prompt-toolkit` dependencies backing the configurator's TOML round-tripping and interactive prompts.
- Scheduler `recurrence_type="cron"` (via `croniter`) for scheduled prompts, alongside the existing fixed-interval recurrence.
- `PendingTurnStore` (`minibot/adapters/memory/pending_turns.py`): persists in-flight message turns so a crash or restart mid-turn replays the message instead of silently dropping the reply.
- Tool output spill generalized: `apply_tool_output_spill` (`minibot/llm/tools/output_spill.py`) now wraps every tool binding (main agent, delegated agents, task workers), swapping oversized results for a managed-file pointer plus preview instead of just `http_client`.
- Browser automation now drives a `playwright-cli` agent skill through `bash`, replacing the `@playwright/mcp` server.
- HTML responses from `http_request` can render as compact, accessibility-tree-style text (`minibot/shared/html_compact.py`) via a new `"compact"` `response_processing_mode`.
- OpenCode Zen/Go and z.ai GLM Coding Plan example provider blocks added to `config.example.toml`/`config.yolo.toml` and the `ProviderConfig` docstring.

### Changed

- The persistent `memory` tool replaces title-based `save` with explicit `create` and ID-only `update`; `get` and `delete` now also require an `entry_id`. Agents must discover IDs with `search` or `list_titles` before mutating an entry.
- Memory entries now use one validated category: `finanzas`, `recordatorios`, `proyectos`, `preferencias`, `salud`, `viajes`, `vehículos`, `contactos`, `seguimiento`, `conocimiento`, or `otros`. `search` and `list_titles` support category, source, and update-date filters.
- No `ALTER TABLE` or schema migration is required: categories remain in the existing `metadata` JSON column. Existing installations only need the one-time data backfill described in the release notes for their stored entries.
- `poetry run minibot-console` is replaced by the `minibot console` subcommand, dispatched from `minibot/app/daemon.py` alongside the new `minibot configure`; `minibot/adapters/config/loader.py` now exposes a shared `resolve_config_path()` helper used by both the loader and the configurator.
- Docs (`docs/getting_started.rst`, `ARCHITECTURE.md`) updated for `minibot configure` and the `minibot console` subcommand.
- `response_processing_mode = "auto"` now renders HTML as compact text by default instead of the older plain-text extractor.
- Skill frontmatter parsing relaxed: the skill-name pattern now allows any characters except path separators/newlines, and frontmatter is parsed with a dedicated scalar-only parser (`parse_skill_frontmatter`) instead of the general YAML frontmatter parser, avoiding failures on non-scalar frontmatter in `SKILL.md` files.

### Fixed

- A turn where the model returned no visible text and no tool calls no longer gets silently dropped; both the interactive and scheduled-task-worker paths now fall back to a short reply.
- Provider quota/billing rejections are now classified via a typed `ProviderHTTPError` from the structured HTTP error body instead of generic failure text, including a dedicated `delegated_agent_quota_exceeded` error code from `agent_delegate`.
- Token-limit autoconfig no longer caps a delegated agent's `max_new_tokens` at the main chat model's configured value when the agent doesn't set its own.
- `html_compact`'s recursion guard now increments depth correctly through transparent wrapper tags (`div`/`span`), preventing a stack overflow on deeply nested markup; `html_to_compact` also catches `RecursionError` and falls back to the plain-text extractor.
- The `http_request` spill-failure notice now reflects the actual reason a managed-file write didn't happen instead of always blaming `max_spill_bytes`.

## [0.4.0] - 2026-04-25

### Added

- RAG support backed by Qdrant, with `rag_index`, `rag_search`, `rag_list_metadata`, and `rag_delete` tools for indexing files, searching chunks, discovering facet values, and deleting indexed data by explicit filters.
- `minibot/adapters/qdrant/AsyncQdrantClient`: async Qdrant HTTP client built on `aiosonic`, with collection bootstrap, point upsert, filtered delete, metadata facet listing, and vector search.
- `minibot/rag/` package for token-aware chunking, document ingestion, sentence-transformer embeddings, optional cross-encoder reranking, and retrieval orchestration.
- PDF ingestion for RAG via optional `pypdf`, with page markers in extracted text and startup/docs wiring for the extra dependency.
- Metadata-aware RAG filters and payloads, including `filename`, `document_id`, `user_id`, `agent_id`, `chat_id`, `tags`, and `categories`.
- `[tools.rag]` config block with embedding, rerank, and result-truncation settings, plus docs for setup, usage, and collection resets.
- RAG dependencies remain manual outside Poetry extras: install `torch` and `sentence-transformers`, and add `pypdf` support via `poetry install --all-extras`.
- RAG setup assets: `docs/rag.rst`, `scripts/rag_clear_collection.sh`, and a disabled-by-default Qdrant service in `docker-compose.yml`.

### Changed

- `bash` can now spill oversized output into a managed temp file and return preview/path metadata instead of forcing large responses inline.
- RAG chunking now uses embedding-token budgets instead of character counts, and the default embedding model changed to `sentence-transformers/all-MiniLM-L12-v2`.
- `rag_search` can optionally rerank a larger semantic candidate set with a cross-encoder before returning final results, and can truncate returned context to a configured token budget.
- Provider debug logging now records response metadata and tool-call names without logging raw provider payloads.

### Fixed

- Re-indexing a document now deletes stale chunks before upserting replacements, including empty re-index passes.
- RAG payload metadata now stores the resolved `filename`, and chunk IDs include scope values to avoid cross-scope collisions.
- RAG indexing rejects binary / non-UTF-8 inputs and enforces managed-root access rules unless file storage explicitly allows outside-root paths.
- Runtime-bound RAG scope filters now reject explicit `user_id`, `agent_id`, or `chat_id` values that do not match the active context.

## [0.3.0] - 2026-04-21

### Added

- `wait` tool: pauses execution for a given number of milliseconds (clamped to `[tools.wait].max_milliseconds`, default 30 000 ms). Useful for browser automation and human-paced interaction flows.
- `minibot-create-tool` Agent Skill wizard under `.agents/skills/minibot-create-tool/`: guided Q&A that scaffolds all required files (tool class, description `.txt`, config model, factory registration) for a new LLM tool.
- Sphinx documentation site under `docs/`, covering getting started, agents, architecture, configuration, tools, scheduler, audio transcription, MCP, security, and prompt packs.
- GitHub Pages deployment workflow for the Sphinx docs, with warning-as-error builds and rebuild triggers for docs, metadata, config examples, and documentation inputs.
- Grouped public tool surface table and `[tools.*]` configuration reference in the generated docs.
- Scheduler wake-on-startup: on `start()`, the nearest pending job is queried and an early wake task is scheduled so jobs due immediately after a restart are not delayed by the full poll interval.
- `get_nearest_pending_run_at()` added to `ScheduledPromptRepository` protocol and `SQLAlchemyScheduledPromptStore`, returning the minimum `run_at` across all pending jobs.
- `list_skills` tool for live skill discovery from disk, with optional query ranking and fuzzy fallback before loading full instructions via `activate_skill`.
- `[tools.skills].preload_catalog` config flag to optionally embed a prompt-time snapshot of skill names/descriptions while keeping `list_skills` as the live refresh path.
- Skill catalog fallback in system prompt: when `activate_skill` is available but `list_skills` is not attached (e.g. filtered by tool policy), the embedded skill catalog from `SkillRegistry.prompt_catalog()` is injected directly so the model has valid skill names without needing dynamic discovery.

### Changed

- README slimmed down to project summary, feature list, demo images, and a link to the full documentation site.
- Tool and config documentation now lives in Sphinx docs instead of standalone `tools/*.md` files.
- Package metadata now points `documentation` at the GitHub Pages documentation site.
- Agent documentation guidance now allows public docstrings when they feed generated docs or clarify public config/tool surfaces.
- Scheduler batch dispatch is now concurrent: `run_pending()` uses `asyncio.gather` so a slow publish no longer blocks other jobs in the same batch; unexpected per-job exceptions are logged individually.
- Scheduler retry delay now includes a `random.uniform(0, 10)` second jitter to prevent thundering-herd retries across a failing batch.
- Skill support no longer embeds the full catalog by default; the main prompt points to `list_skills`, and `activate_skill` remains responsible for loading full skill bodies on demand.

### Removed

- Legacy `tools/*.md` documentation files after migrating the public tool reference into Sphinx.
- Remaining Lua/Lupa config documentation and loader compatibility remnants.

### Fixed

- Scheduler no longer silently skips missed recurrence intervals; a `WARNING` is logged with `job_id` and the number of skipped intervals when the scheduler catches up after a gap.
- Scheduler startup now schedules the nearest wake before spawning the background loop, avoiding a partially running service if initial wake lookup fails.

### Added

- `pre_response` tool: agents call this before their final plain-text answer to declare `kind`, `meta`, and `attachments` metadata. Replaces the structured `AssistantRuntimePayload` JSON schema as the mechanism for conveying render hints and file attachments.
- `shell_agent` specialist (`agents/shell_agent.md`) using `gpt-5.4-nano` with high reasoning for bash and filesystem tasks.
- Async task execution over RabbitMQ: new `spawn_task`, `cancel_task`, and `list_tasks` tools plus `RabbitMQConsumerService`, `TaskManager`, and an isolated subprocess worker that can run specialist agents with a restricted tool allowlist, retry on provider rate limits, and emit message / file events back into the main event bus.
- Optional task-system configuration under `[tools.tasks]` and `[rabbitmq]`, plus a `rabbitmq` Poetry extra (`aio-pika`, `aiopipe`) and Docker/dev wiring for a local RabbitMQ service.

### Changed

- Agent runtime continuation is now driven purely by the tool-call loop: any step with tool calls continues; a step with no tool calls is the final answer. The outer `should_continue` / `_resolve_continuations` loop is removed entirely.
- `browser_agent.md` system prompt rewritten to remove the old structured JSON output contract (`answer`, `should_continue`, `attachments`); screenshot attachments are now declared via `pre_response` before the final answer. `pre_response` added to `tools_allow`.
- `count_tool_messages` (used by `RuntimeOrchestrationService` guardrail checks and delegated tool-use enforcement) now excludes `pre_response` calls from the count, so a turn that only calls `pre_response` is not treated as having executed a real tool.
- Container / daemon wiring now instantiates the task manager and RabbitMQ consumer only when `rabbitmq.enabled` is set, and tool assembly exposes task tools only when both RabbitMQ and `[tools.tasks]` are enabled.
- Telegram channel guidance now tells agents to answer with direct renderable text instead of the old `{"answer": ...}` wrapper, while `response_parser` still accepts the legacy structured answer shape for compatibility during migration.

### Removed

- Structured output infrastructure: `AssistantRuntimePayload` response schema, `main_assistant_response_model` / `main_assistant_response_schema`, `RuntimeStructuredOutputValidator`, `_DelegatedPayload`, and all `response_schema` / `local_response_model` parameters from `generate()` call sites.
- `ratchet-sm` runtime dependency: `ToolGuardrailValidator` rewritten with plain JSON parsing and Pydantic validation; `has_pseudo_tool_call_tag` inlined.
- `structured_output_mode` config field and its `provider_with_fallback` / `prompt_only` / `provider_strict` variants removed from `[llm]` config, `config.example.toml`, and README.

### Fixed

- `provider_factory._complete` was calling `self._provider.complete(...)` instead of `acomplete`; fixed to use the correct async method, resolving an `AttributeError` at runtime.
- Default installs without the `rabbitmq` extra no longer fail on startup when RabbitMQ is disabled; optional RabbitMQ / task imports are now deferred behind the feature flag.
- RabbitMQ dispatch now guards task-spawn failures so messages are requeued and semaphore permits are not leaked, and Telegram task attachments reject paths that escape the managed files root.

## [0.2.0] - 2026-04-07

### Added

- xAI native tool support for the `openai_responses` provider: `web_search` and `x_search` tools are injected at the provider level when `llm.xai.web_search_enabled` / `llm.xai.x_search_enabled` are set and the `base_url` resolves to `api.x.ai`. Domain/handle allow- and block-lists, image/video understanding flags, and date-range filters are all configurable under `[llm.xai.web_search]` and `[llm.xai.x_search]`.
- Runtime capability hints injected into the system prompt each turn: the model is told which provider-native tools (e.g. web search, X search) are active, and whether agent delegation is available.
- `provider_tool_calls` metric tracked end-to-end: usage parsing → `LLMGeneration` → `AgentRuntime` → `AgentRuntimeResult` → `SessionStateService`. Provider-native tool calls are now counted alongside local tool calls for guardrail bypass and session-state reporting.
- Structured logging for each agent runtime provider step (start, completion, failure) including `duration_ms`, provider name, and step index; same for delegated agent invocations.
- `PatchedOpenAIResponsesProvider` subclass that extends `OpenAIResponsesProvider` to support mixed tool lists (standard `Tool` objects alongside raw native-tool dicts).
- `provider_target.py`: URL-based provider resolution (`resolve_target_provider`, `infer_provider_from_base_url`) to detect xAI, OpenRouter, or OpenAI from `base_url`.
- `provider_capabilities.py`: builds provider-native tool payloads and capability hint strings from config.
- HTTP client large-response spill support: `[tools.http_client]` can now save oversized responses to managed temp files via `spill_to_managed_file`, `spill_after_chars`, `spill_preview_chars`, `max_spill_bytes`, and `spill_subdir`; spilled responses return a preview plus `body_notice`, `body_file_path`, `body_file_absolute_path`, and `body_file_bytes_written` so file/grep tools can inspect the full response.
- Public tool documentation under `tools/`, including a tool index plus purpose, configuration, interface, and safety notes for each canonical MiniBot tool.

### Changed

- Config loader now distinguishes files from directories: explicit paths that point to a directory raise `ValueError` instead of falling back to defaults; default-path candidates that are directories are skipped.
- Guardrail is skipped when `provider_tool_calls > 0` (not just when local tool messages exist), preventing redundant guardrail evaluation after provider-side tool use.
- Continuation loop in `RuntimeOrchestrationService` coerces a visible `should_continue=true` response to final when no remaining work is detectable (no local tool messages and no provider tool calls), avoiding infinite loops on provider-native-tool-only turns.
- `browser_agent.md` no longer hard-codes a model/provider; agent model selection falls back to the orchestration default.
- Main-agent prompt policy is leaner, with tool-use and delegation guidance moved into focused prompt fragments instead of being duplicated in the base system prompt.

### Removed

- Lua/lupa integration removed: `config.lua` support, `[tools.lua_custom]`, the `lua` extras group, and the `minibot-config toml-to-lua` CLI command. The added complexity was not justified at this stage of the project. Dynamic config via Python may be revisited in a future release.

### Fixed

- `delegated_timeout` error payload now includes `provider` and `model` fields for easier debugging.
- Responses API previous-response reuse is now tied to the system-prompt fingerprint, preventing stale `previous_response_id` state from being reused after prompt/capability changes.
- Structured-output schema fallback now catches additional provider rejection shapes such as invalid `response_format` schemas and unsupported `allOf` usage.

## [0.1.1] - 2026-03-15

### Changed

- Version bump to work around PyPI filename reuse restriction on `0.1.0`.

## [0.1.0] - 2026-03-15

### Changed

- `StructuredOutputValidator` rewritten to own the validation loop directly (no longer delegates to `ratchet_sm`'s `StateMachine`): parse-error and schema-validation failures now emit structured `RetryAction` with per-attempt prompt patches via `ValidationFeedback` / `_render_schema_retry_prompt` / `_render_pydantic_retry_prompt`, giving richer normalization feedback to the LLM on each retry.
- Dict-schema path now validates against `validate_json_schema_instance` and returns the raw parsed dict (preserving `null` values); Pydantic-model path validates via `model_validate` and serializes with `model_dump(exclude_none=True)`.

### Added

- Agent Skills support: load skill instruction files from `.agents/skills/` or `.claude/skills/` directories (project- and user-level); skills are listed in the system prompt and loaded on demand via the new `activate_skill` tool.
- `[skills]` config block with optional `paths` override.
- `minibot/shared/frontmatter.py` shared YAML frontmatter parser (reused by both agent and skill loaders).

### Fixed

- `SkillDefinitionConfig` now rejects unknown frontmatter keys (`extra="forbid"`), logging a warning and skipping the skill instead of silently ignoring typos.

## [0.0.9] - 2026-03-15

### Added

- New `general_agent` specialist (`agents/general.md`) for offloading simple and intermediate tasks with MCP tools excluded by default.
- Token-limit auto-configuration at startup (`minibot/app/token_limits_autoconfig.py`): fetches the models catalog from `models.dev` and automatically sets `max_history_tokens` and `max_new_tokens` for the main model and each agent spec based on real context/output limits.
- `structured_output_mode` config knob supporting `"prompt"` mode: when schema-based responses are not supported by a model, the schema is injected into the system prompt instead of being sent as a native response schema.
- New `minibot/llm/services/structured_output_policy.py` module with helpers to normalize output modes, decide whether to send a response schema natively, and augment system prompts with schema guidance.
- New `minibot/llm/services/reasoning_replay.py` module for replaying reasoning steps during structured-output retries.
- Agent name and description validation warnings in `agent_definitions_loader` (name pattern check, description length cap).
- `fetch_agent_info` tool description file added (`minibot/llm/tools/descriptions/fetch_agent_info.txt`).

### Changed

- `complete_with_schema_fallback` now applies provider-agnostic retry logic (previously OpenRouter-only): any provider can retry without `response_schema` and fall back to prompt-injected schema guidance.
- `generate_with_tools` now accepts `local_response_model` and `structured_output_mode` parameters; structured validator now uses the local Pydantic model when available.
- Structured validation `FailAction` now returns a deterministic user-facing fallback payload with `should_continue: false` instead of a raw dict dump.
- Agent runtime and delegation flow hardened: delegation trace, response parser, and runtime service were refined for cleaner structured-output handling and delegation result extraction.
- `browser_agent.md` output contract updated: `should_answer_to_user` field replaced by `should_continue`, and screenshot instructions generalized to tool-agnostic guidance.
- Delegation tools (`fetch_agent_info`, `invoke_agent`) descriptions updated; `list_agents` description removed.
- Main agent system prompt and channel prompts (console, Telegram) simplified.
- `prompts/policies/delegation.md` removed; delegation guidance consolidated into tool descriptions and the main system prompt.

### Fixed

- Schema fallback retry no longer leaks internal `_structured_output_prompt_schema` key to the provider call.
- Agent registry and dispatcher startup logging improved for enabled agents and tools.

## [0.0.8] - 2026-03-08

### Added

- Ratchet-backed structured output validation (`minibot/app/runtime_structured_output.py`) with schema-aware retries and deterministic fallback payloads.
- Runtime dependency `ratchet-sm[pydantic]` for structured output state-machine validation.
- Expanded runtime tests covering structured-output success, retry recovery, retry exhaustion fallback, step-budget retry behavior, and custom validator schemas.
- New `memory(action="list_titles")` operation for lightweight memory discovery (`id`, `title`, `updated_at`, `source`) with optional query filtering.
- Optional tool suite additions: `bash`, `apply_patch`, `grep`, and `transcribe_audio` (with dedicated tool descriptions and patch-engine support).
- New `code_read` managed-file tool for bounded line-window reads (`path`, `offset`, `limit`).
- Audio transcription runtime support via optional `faster-whisper` (`stt` extra) plus auto-transcribe of short incoming Telegram audio/voice attachments.
- Telegram incoming media mapper for consistent photo/document/audio/voice file naming and attachment metadata (including `duration_seconds` for audio inputs).
- New tool/config surfaces for `[tools.bash]`, `[tools.apply_patch]`, `[tools.grep]`, `[tools.audio_transcription]`, and `tools.file_storage.allow_outside_root`.
- `minibot-console --verbose` option to mirror runtime logs to stdout for local debugging.
- `config.yolo.toml`, `docker-requirements.txt`, and container runtime updates to support full-capability local stacks (including Playwright MCP and STT prerequisites).

### Changed

- `AgentRuntime` now validates structured final responses, retries invalid payloads with repair prompts, and returns safe fallback structured payloads after max attempts.
- Delegated-agent payload extraction now validates against strict Pydantic schemas instead of permissive coercion.
- Structured response parsing now requires strict `answer` object + boolean `should_answer_to_user` semantics.
- Canonical render kind was standardized from `markdown_v2` to `markdown` across channel schema, handler/prompt paths, and Telegram prompt guidance.
- Dispatcher/console startup logging now includes enabled main-agent tool names for observability.
- Memory search now uses a two-stage FTS strategy: strict token matching first, then relaxed matching when strict results are empty.
- File storage and filesystem tools now support optional yolo-mode path handling (absolute paths outside managed root), and tool responses include canonical path metadata (`path_relative`, `path_absolute`, `path_scope`).
- Handler runtime now tracks recent filesystem paths from tool outputs and injects recent path context into follow-up turns to improve tool argument accuracy.
- Tool-use guardrail classification now uses a ratchet-backed validator and is skipped when tools already executed in the same runtime pass.
- OpenRouter request building now carries reasoning `effort` in provider kwargs and auto-enables reasoning when effort is present.
- Environment prompt fragments now include cwd plus resolved filesystem root/path-mode guidance.
- Main handler orchestration was further decomposed into `LLMTurnService` plus focused collaborators for input, prompting, runtime execution, compaction, and metadata assembly.
- Telegram channel plumbing was split into dedicated authorization, incoming-media collection, and outbound-sender components to isolate responsibilities.
- LLM generation/runtime loops now apply targeted recovery for truncated tool arguments and pseudo tool-call tags before hitting fallback behavior.
- Tool registration now uses feature-based assembly and canonical tool-label reporting, and auto-enables `code_read` whenever file storage tooling is enabled.

### Fixed

- Console command startup no longer assumes a full `logging.Logger` interface in tests; info-level startup logging is now defensive for lightweight logger doubles.
- `memory(action="get")` misses by title now return `suggested_titles` when similar entries exist, improving memory recall and follow-up selection.
- Tool execution error payloads now include deterministic failure signatures, improving repeated-failure diagnostics in tool loops.
- Agent runtime now short-circuits repeated identical tool failures/iterations earlier, returning deterministic fallback payloads instead of looping.
- Runtime tool execution now normalizes legacy tool aliases (`http_client`, `calculator`, `datetime_now`, `artifact_insert`) to canonical names for compatibility.

## [0.0.7] - 2026-02-25

### Added

- Internal service modules for handler/runtime orchestration (`minibot.app.handlers.services.*`) and LLM request assembly/execution (`minibot.llm.services.*`) to separate state, compaction, tool-loop, schema, and usage concerns.
- Shared async retry helper at `minibot/shared/retries.py` reused by LLM/bootstrap paths.

### Changed

- Refactored `LLMMessageHandler` and surrounding runtime wiring to delegate state/metadata/input/prompt/runtime/compaction responsibilities to focused services while preserving behavior.
- Responses API state and compaction flow were tightened for clearer memory routing and more consistent compaction prompting/tool-usage guidance.
- Provider/client bootstrap path now applies transport behavior based on endpoint scheme, with HTTP/2 used only for HTTPS-capable endpoints.

### Fixed

- Local/non-HTTPS LLM endpoints (for example Ollama over plain HTTP) now avoid forced HTTP/2, reducing bootstrap/connection failures.

## [0.0.6] - 2026-02-20

### Added

- Packaged tool-description resources under `minibot/llm/tools/descriptions/*.txt` plus a cached `description_loader` for loading complex tool guidance from files.
- New unified `read_file` tool for reading UTF-8 text files from managed storage (with truncation metadata), complementing `filesystem` + `glob_files` workflows.
- File-based main-agent system prompt support via `prompts/main_agent_system.md` (`llm.system_prompt_file`), with startup fail-fast validation when configured.
- Optional main-agent guardrail plugin architecture with `[orchestration].main_tool_use_guardrail` (`"disabled"` by default, `"llm_classifier"` opt-in).
- Internal handler collaborators for clearer orchestration boundaries: `delegation_trace`, `response_parser`, and `incoming_files_context` modules.

### Changed

- Tool catalog simplified around unified action tools:
  - `filesystem` is now the primary file-operation surface (list/glob/info/write/move/delete/send).
  - `memory` is now the only exposed user-memory tool (sub-tools are internal-only).
  - `python_exec` and `history` unified wrappers were removed in favor of direct tools (`python_execute`, `python_environment_info`, `chat_history_info`, `chat_history_trim`).
- Delegation tools were simplified to `fetch_agent_info` and `invoke_agent`; the `agent_delegate` wrapper tool was removed.
- Main system prompt was simplified, with tool descriptions treated as the authoritative source for tool-specific behavior.
- Memory and delegation guidance was expanded so the model more proactively uses contextual memory lookup and specialist-agent discovery/delegation.
- Direct delete fallback in `LLMMessageHandler` now routes through `filesystem(action="delete")`.
- Telegram output now accepts normal Markdown and converts it to Telegram MarkdownV2 via `telegramify-markdown` at send time (with plain-text fallback on formatter errors).
- Compaction flow now preserves exactly two post-compaction memory entries (`user` compaction request + `assistant` summary) and can emit the generated summary in `compaction_updates`.
- Token trace semantics now distinguish pre-compaction totals from compaction-call usage and include guardrail-classifier token usage in session accounting.
- `LLMMessageHandler` runtime path was refactored to keep behavior while isolating guardrail/delegation parsing and retry orchestration.

### Removed

- Exposed granular file tools (`list_files`, `create_file`, `file_info`, `move_file`, `delete_file`, `send_file`) and the alias `artifact_insert` from the public tool surface.
- Exposed user-memory sub-tools (`user_memory_save`, `user_memory_get`, `user_memory_search`, `user_memory_delete`) and the `agent_delegate` tool.

### Fixed

- Guardrail retry path now preserves delegated unresolved-result handling, so bounded delegation fallback still applies when guardrail retry is active.
- Guardrail classifier token usage now contributes to session-level token counters used by compaction thresholds and token metadata.

## [0.0.5] - 2026-02-16

### Added

- Specialist-agent orchestration with file-defined agent specs (`./agents/*.md`), delegation tools (`fetch_agent_info`, `invoke_agent`, `agent_delegate`), and per-agent tool scoping for local tools + MCP servers.
- Console channel support (`minibot-console`) for REPL and one-shot local conversations through the same dispatcher/handler pipeline used by Telegram.
- Provider credential registry (`[providers.<name>]`) plus per-agent LLM overrides (provider/model/runtime params), including OpenRouter provider-routing and reasoning toggles.
- Optional token-aware conversation compaction controls (`memory.max_history_tokens`) with token tracing metadata and optional user-facing compaction updates.
- Unified action-style tool facades (`filesystem`, `history`, `memory`, `schedule`) alongside existing granular tools.

### Changed

- Configuration model now separates provider credentials from `[llm]`, adds `[orchestration]` and `[tools.browser]` blocks, and expands memory controls for history trimming/compaction behavior.
- Main-agent runtime now supports tool ownership modes (`shared`, `exclusive`, `exclusive_mcp`) so specialist-owned tools can be hidden from the main agent and accessed via delegation.
- Tool argument parsing and schema handling were standardized across built-in tools with stricter object schemas and shared validation helpers.
- MCP bridge integration now injects Playwright output-dir defaults, sanitizes `null` payload fields, and improves result shaping/logging for large or binary-heavy responses.
- LLM runtime metadata now includes richer token/delegation traces for observability and downstream channel handling.

### Fixed

- OpenAI strict function-schema compatibility for tool definitions (including MCP-exposed tools), reducing invalid function-parameter failures.
- OpenRouter requests now retry without response schemas when JSON-mode/schema errors are returned by incompatible models.
- MCP stdio transport now handles chunked output and ignores non-JSON lines, improving reliability with noisy MCP server stdout/stderr behavior.

## [0.0.4] - 2026-02-13

### Added

- MCP bridge tooling with stdio/HTTP transports, dynamic tool discovery, and namespaced MCP tool bindings.
- Channel prompt pack loading (`llm.prompts_dir`) so per-channel prompt fragments can be composed with the base system prompt.
- Managed file storage enhancements: glob-style file search plus recursive folder deletion controls.
- New runtime/LLM tuning knobs for agent timeout, request socket timeouts, and retry behavior.

### Changed

- Tooling and docs now position browser automation through MCP servers (for example Playwright MCP) instead of dedicated Playwright config.
- CI and local setup docs now standardize dependency install commands on `poetry install --all-extras`.
- Tool/config schema wiring was expanded for MCP server registration and stricter tool schema compatibility.

### Fixed

- Duplicate outbound message handling in dispatcher/channel flow.
- OpenAI tool schema strictness issues that could surface as invalid function parameter errors.

## [0.0.3] - 2026-02-10

### Added

- Python execution artifact flow: `python_execute` can now generate files and persist them into managed storage for later delivery.

### Changed

- Channel delivery flow now supports receiving Python-generated files in Telegram through managed file events (`send_file`/`OutboundFileEvent`).

## [0.0.2] - 2026-02-10

### Added

- Managed workspace file tooling behind `tools.file_storage` (`list_files`, `file_info`, `create_file`, `move_file`, `delete_file`, `send_file`, `self_insert_artifact`).
- New local file storage adapter with path-safety checks, write-size limits, and metadata-aware file listing.
- Agent runtime loop (`AgentRuntime`) with directive support, runtime limits, and managed-file rendering for multimodal providers.
- Channel models/events for file responses (`ChannelFileResponse`, `OutboundFileEvent`) and incoming media references (`IncomingFileRef`).

### Changed

- Telegram media handling now persists inbound photos/documents to managed temporary storage and passes file references through message metadata.
- Telegram outbound flow now supports sending files via `send_document` when tools emit outbound file events.
- LLM orchestration now supports step-wise runtime execution (`complete_once` + runtime tool execution path) and wires trusted directive tools in `LLMMessageHandler`.
- Tool factory wiring now injects event bus support for file tools and enables file-storage tool registration through config.

### Documentation

- Updated README, architecture docs, and example config with managed file workspace and file-storage tool configuration details.

## [0.0.1] - 2026-02-10

### Added

- First release.

[Unreleased]: https://github.com/sonic182/minibot/compare/0.38.0...HEAD
[0.38.0]: https://github.com/sonic182/minibot/compare/0.37.0..0.38.0
[0.37.0]: https://github.com/sonic182/minibot/compare/0.36.1..0.37.0
[0.36.1]: https://github.com/sonic182/minibot/compare/0.36.0..0.36.1
[0.36.0]: https://github.com/sonic182/minibot/compare/0.35.0..0.36.0
[0.35.0]: https://github.com/sonic182/minibot/compare/0.34.0..0.35.0
[0.34.0]: https://github.com/sonic182/minibot/compare/0.33.0..0.34.0
[0.33.0]: https://github.com/sonic182/minibot/compare/0.32.0..0.33.0
[0.32.0]: https://github.com/sonic182/minibot/compare/0.31.0..0.32.0
[0.31.0]: https://github.com/sonic182/minibot/compare/0.30.0..0.31.0
[0.30.0]: https://github.com/sonic182/minibot/compare/0.29.0..0.30.0
[0.29.0]: https://github.com/sonic182/minibot/compare/0.28.0..0.29.0
[0.28.0]: https://github.com/sonic182/minibot/compare/0.27.0..0.28.0
[0.27.0]: https://github.com/sonic182/minibot/compare/0.26.0..0.27.0
[0.26.0]: https://github.com/sonic182/minibot/compare/0.25.2..0.26.0
[0.25.2]: https://github.com/sonic182/minibot/compare/0.25.1..0.25.2
[0.25.1]: https://github.com/sonic182/minibot/compare/0.25.0..0.25.1
[0.25.0]: https://github.com/sonic182/minibot/compare/0.24.0..0.25.0
[0.24.0]: https://github.com/sonic182/minibot/compare/0.23.1..0.24.0
[0.23.1]: https://github.com/sonic182/minibot/compare/0.23.0..0.23.1
[0.23.0]: https://github.com/sonic182/minibot/compare/0.22.1..0.23.0
[0.22.1]: https://github.com/sonic182/minibot/compare/0.22.0..0.22.1
[0.22.0]: https://github.com/sonic182/minibot/compare/0.21.0..0.22.0
[0.21.0]: https://github.com/sonic182/minibot/compare/0.20.0..0.21.0
[0.20.0]: https://github.com/sonic182/minibot/compare/0.19.0..0.20.0
[0.19.0]: https://github.com/sonic182/minibot/compare/0.18.0..0.19.0
[0.18.0]: https://github.com/sonic182/minibot/compare/0.17.0..0.18.0
[0.17.0]: https://github.com/sonic182/minibot/compare/0.16.0..0.17.0
[0.16.0]: https://github.com/sonic182/minibot/compare/0.15.0..0.16.0
[0.15.0]: https://github.com/sonic182/minibot/compare/0.14.3..0.15.0
[0.14.3]: https://github.com/sonic182/minibot/compare/0.14.2..0.14.3
[0.14.2]: https://github.com/sonic182/minibot/compare/0.14.1..0.14.2
[0.14.1]: https://github.com/sonic182/minibot/compare/0.14.0..0.14.1
[0.14.0]: https://github.com/sonic182/minibot/compare/0.13.0..0.14.0
[0.13.0]: https://github.com/sonic182/minibot/compare/0.12.0..0.13.0
[0.12.0]: https://github.com/sonic182/minibot/compare/0.11.0..0.12.0
[0.11.0]: https://github.com/sonic182/minibot/compare/0.10.0..0.11.0
[0.10.0]: https://github.com/sonic182/minibot/compare/0.9.0..0.10.0
[0.9.0]: https://github.com/sonic182/minibot/compare/0.8.0..0.9.0
[0.8.0]: https://github.com/sonic182/minibot/compare/0.7.0..0.8.0
[0.7.0]: https://github.com/sonic182/minibot/compare/0.6.0..0.7.0
[0.6.0]: https://github.com/sonic182/minibot/compare/0.5.0..0.6.0
[0.5.0]: https://github.com/sonic182/minibot/compare/0.4.0..0.5.0
[0.4.0]: https://github.com/sonic182/minibot/compare/0.3.0..0.4.0
[0.3.0]: https://github.com/sonic182/minibot/compare/0.2.0..0.3.0
[0.2.0]: https://github.com/sonic182/minibot/compare/0.1.1..0.2.0
[0.1.1]: https://github.com/sonic182/minibot/compare/0.1.0..0.1.1
[0.1.0]: https://github.com/sonic182/minibot/compare/0.0.9..0.1.0
[0.0.9]: https://github.com/sonic182/minibot/compare/0.0.8..0.0.9
[0.0.8]: https://github.com/sonic182/minibot/compare/0.0.7..0.0.8
[0.0.7]: https://github.com/sonic182/minibot/compare/0.0.6..0.0.7
[0.0.6]: https://github.com/sonic182/minibot/compare/0.0.5..0.0.6
[0.0.5]: https://github.com/sonic182/minibot/compare/0.0.4..0.0.5
[0.0.4]: https://github.com/sonic182/minibot/compare/0.0.3..0.0.4
[0.0.3]: https://github.com/sonic182/minibot/compare/0.0.2..0.0.3
[0.0.2]: https://github.com/sonic182/minibot/compare/0.0.1..0.0.2
[0.0.1]: https://github.com/sonic182/minibot/releases/tag/v0.0.1
