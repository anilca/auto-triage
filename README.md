# auto triage

A single-user Python inbox for Microsoft Teams. Review short English replies to questions and alerts alongside conversation context, repository excerpts and monitoring evidence. Keep drafts local or approve individual replies in Chrome.

## Try it locally

Install Git, Python 3.11+ and [uv](https://docs.astral.sh/uv/). Run from the repository root.

```sh
uv sync --locked
uv run python -m triage
```

Open [the inbox](http://127.0.0.1:8765). Demo mode uses fictional messages and a separate SQLite file. Approvals only change local history. Use Ctrl+C to stop the server. Pass `--port 8766` to run a second instance on a different port.

## Connect your Teams inbox

The example uses **Chrome, Codex CLI and manual approval**. No `.env` file, separate API keys or Entra registration are required for this setup. Sign in to Teams Web and Codex CLI. Add monitoring and documentation connectors only if you want to use them.

### Choose an analysis provider

Set `provider` at the top of `.local/config.toml`, before any channel or service tables. Restart auto triage after changing it.

- `provider = "codex"` uses the active ChatGPT login through [Codex CLI](https://learn.chatgpt.com/docs/non-interactive-mode). Install Codex CLI (tested with 0.170.0), run `codex login` if necessary and verify `codex login status` reports ChatGPT. Check that the selected workspace is approved for the data. auto triage does not pin a workspace. This uses workspace allowances and permissions. No OpenAI API key is needed. auto triage defaults to `gpt-6.2-sol` with high reasoning effort.
- `provider = "openai"` uses the Responses API and the `model` setting. Set `OPENAI_API_KEY` in `.env`. Older configurations that omit `provider` still use this mode.

Codex classifies the question, optionally suggests follow-up search terms and drafts a reply. Alerts reach Codex only after the local evidence checks pass. Python performs Git and monitoring searches. auto triage passes untrusted text on stdin in an ephemeral temporary directory, requests the read-only profile and disables shell commands, web search, apps, plugins and hooks. It checks the CLI sandbox banner and validates structured JSON before accepting an answer. A missing banner, CLI timeout (120 seconds per call), invalid output or login failure blocks analysis. auto triage never falls back to API billing. Check CLI compatibility after upgrades. ChatGPT workspace data policies still apply.

### Use an existing Chrome session

Chrome mode works with the English Teams Web interface at `https://teams.cloud.microsoft/`. It requires no Entra app registration. It reads rendered messages and uses the Teams editor without exporting cookies or session tokens.

1. From the project root, run `mkdir -p .local` and `cp -n config.example.toml .local/config.toml`. Keep the local directory private. Existing configurations are preserved.
2. Set `chrome_profile` to the exact Teams display name shown in the profile picture label. For alert monitoring, uncomment a channel entry using the decoded channel ID and team ID from the Teams link. The optional tenant value and profile name identify the local database. Keep both unchanged when upgrading. Use a single work profile per installation. Display name matching alone cannot distinguish accounts with identical names.
3. Choose a provider and configure the evidence sources below. In API mode without the key, direct messages and mention candidates appear for manual drafting and alerts stay local. Review the data handling section before enabling analysis.
4. Run `uv run python -m triage --chrome --port 8766`. Open `chrome://extensions` in Chrome, enable Developer mode and choose **Load unpacked**. Select the generated **.local/relay-chrome** directory printed by the server. On macOS press Command+Shift+G in the directory picker and paste the absolute path. Never share this folder. It contains a local pairing secret.
5. Refresh existing Teams tabs. Keep the alert channel open in a dedicated tab and open the chats you want to monitor. Click the extension icon for [the Chrome inbox](http://127.0.0.1:8766). The badge shows **OFF** when the backend cannot be reached and **ID** when the English profile label does not match.
6. Restart the server after changing settings. Reload the extension and refresh Teams after changing the port, profile, pairing key, delivery mode, watcher settings, lookback or extension code. Remove the extension to disconnect it.

Chrome reads up to 30 rendered messages per open view every four seconds, subject to Chrome background throttling. It uses message timestamps and the configured lookback. Ordinary tab scanning covers only open conversations. The personal Mentions watcher enabled in the example can discover other conversations. It detects standard direct chats, visible mentions in group chats and configured channel posts, and bot posts in alert channels. Nested replies, hidden messages and other layouts may be missed. Changes to Teams markup can break detection. Keep the original message loaded and the editor empty when approving. The extension verifies the current conversation and message before clicking Send. If confirmation fails, check Teams for a posted message or an unsent draft before taking further action.

### Start at login and receive desktop notifications on macOS

Configure Chrome mode with either `approval_only = true` or `draft_only = true`. Stop any manually started auto triage process on the same port. To enable desktop notifications, add `desktop_notifications = true` at the top of `.local/config.toml`. From the repository root, run these commands as your normal user.

```sh
.venv/bin/python -m triage.macos install --port 8766
.venv/bin/python -m triage.macos status
.venv/bin/python -m triage.macos test-notification
```

The installer creates a per-user LaunchAgent at `~/Library/LaunchAgents/local.relay.triage.plist`. It starts the backend immediately and at login, and restarts it after an unexpected failure. Chrome and a signed-in Teams tab must still be open for monitoring. Logs are in `.local/relay.log` and `.local/relay-error.log`. The installer includes the directories of Codex CLI, Azure CLI and `uvx` in the service search path. For Jira and Confluence, run `uvx --offline mcp-atlassian --version` in the installation shell to check that the connector is cached. Repeat the install command after changing the local configuration or switching tool installations. To stop the service and remove the login item, run `.venv/bin/python -m triage.macos uninstall` before moving or deleting the checkout.

A new question or alert draft triggers a generic notification. It omits names, message content and evidence. Regeneration, manual edits and recovery events do not trigger notifications. If the test banner is missing, check System Settings → Notifications for the AppleScript notification sender and review Focus settings. Notification failures leave saved drafts available.

### Approve individual replies in Chrome

Set the following top-level options in `.local/config.toml`, restart auto triage, reload the unpacked extension and refresh Teams. This mode keeps local analysis and blocks automatic delivery even if an automatic alert rule matches. Setting `draft_only = true` disables all delivery and takes precedence.

```toml
approval_only = true
draft_only = false
auto_reply = false
```

Choose **Edit** and **Save edit** to save text locally. **Approve & Send** previews the current text including unsaved edits, the source message and destination. Only **Send to Teams** in the confirmation dialog requests delivery. **Cancel** returns to the draft. Recovered alerts have no reply controls.

The extension checks open Teams tabs for up to one minute and can open the original Teams link in a new tab. If prompted, continue in the web app. Keep the original message visible and the editor empty. auto triage never sends from the Mentions detail pane. Use a separate Teams tab for reviewing messages and replying. The dedicated watcher returns to Mentions automatically. Chat replies use the conversation editor. Channel replies require a thread-specific editor. auto triage checks the profile, conversation, message ID, author and source text and rejects ambiguous targets. If the editor or target cannot be verified, check Teams for unsent text before approving again. Confirmed replies move to History. An uncertain result requires a manual check in Teams and never triggers an automatic retry.

### Watch personal mentions across channels

Set top-level `watch_mentions = true` and either `draft_only = true` or `approval_only = true` in the local configuration. Restart the server, reload auto triage under `chrome://extensions` and refresh Teams. auto triage opens one dedicated background tab in the signed-in Chrome profile. The storage permission keeps its tab ID in Chrome session storage. The dedicated tab scans Chat → Mentions whether visible or hidden. It can select a different card while you are viewing it. Use a separate tab for regular Teams activity. Opening a mention may mark it read in Teams. Scanning never uses the message editor.

Look for **Mentions · watching** or **Mentions · reading** in the inbox. **Connecting** means the server is waiting for its first report after startup. **Offline** means no report arrived within 60 seconds of startup or the last report is at least 100 seconds old. **Waiting** means the Mentions list is unavailable. **Profile** indicates a missing or mismatched Teams profile. **Unmatched** means a card could not be tied to a single personal mention and will be retried. A Chrome alarm checks the dedicated tab every 30 seconds, recreates a closed watcher and wakes a discarded Teams tab. Teams site access lets auto triage check the target origin before recovery. Chrome may delay alarms or timers during sleep. Keep Chrome running and Teams signed in. Reload the unpacked extension and refresh Teams after extension updates.

New Chrome question candidates appear as **Analyzing** while queued or processing. Answered or unrelated messages disappear after classification. The visible inbox checks for changes every three seconds. It defers reloads during editing, confirmation or conversation review. If the server restarts during analysis, interrupted questions show an error until rediscovered.

The watcher checks personal mentions from people. Automated Workflows cards and bot notifications are excluded from personal mention intake. The extension scans rendered personal mention cards inside `lookback_hours` and after the optional `mentions_since_ms` Unix timestamp. **Conversation Context** shows excerpts used for analysis and rewriting. auto triage reads up to 10 earlier messages in direct chats or 15 in groups. In channels it uses the selected Mentions thread or an explicit reply chain, keeping the root and up to 14 recent preceding replies when available. It includes a visible quote or forward (up to 4,000 characters) and up to six later messages from other people. Ordinary excerpts are limited to 600 characters each. Only rendered messages are available.

The provider receives these excerpts for question interpretation, repository and service selection, and drafting. The local database retains the excerpts. Up to six later messages from your own profile are also checked for answers but only their fingerprint is retained. A clear answer from any participant can hide a question on recheck. Clarifications and acknowledgments should leave the draft visible. Responses in another conversation, virtualized history, edited posts, suspended tabs, translated UI labels and model classification errors can cause misses.

For open questions auto triage searches configured Git repositories, Jira, Confluence and up to three relevant monitoring services. The draft explains the symptom when the evidence supports a cause. The assessment separates direct observations from other possible causes and identifies gaps in the evidence. No posting permissions or channel entries are needed for this watcher. It does not backfill the entire Teams history.

### Investigating questions

Set the top-level `question_environments` map and a fixed `question_scope` on each participating Datadog MCP service as shown in `config.example.toml`. Keep the service filter and any required access restrictions in the scope. auto triage matches aliases in the question first, then earlier messages, and searches up to four configured environment tags separately. Use `question_default_scope` for questions without a recognized environment. Otherwise the fallback is the existing `datadog_query`, which may exclude successful requests. Services without a question scope retain the 15-minute monitoring query. Alert queries are unchanged.

Each scoped search covers one hour before the message through the earlier of now or six hours after it. auto triage samples up to 60 service errors and separately looks for the first order-style reference (two to eight uppercase letters followed by six to sixteen digits). This sends the reference to the configured Datadog connector. The inbox and model receive up to eight distinct examples per search, including available paths, parameter names, status codes, trace IDs and short exception excerpts. Review your data policy before enabling this feature. Redaction is best effort. A separate service error may affect other requests, and a successful HTTP response alone cannot establish what appeared on screen.

When repository searches are configured, or monitoring and Jira are enabled together, the model can propose a second search using up to six literal source fragments and three Jira terms found in the evidence. The first four fragments also run against ordinary working copies. Python runs the searches against the configured repositories and Jira project. The model cannot execute commands or supply queries. Local code may differ from deployed builds.

Select **Investigate again** on an unsent local question to refresh the evidence and compare a separate suggestion with your saved draft. Use **Copy suggestion** and **Edit** to adopt it. Only the saved draft can be approved. The initial investigation does not poll for later events. A fresh investigation replaces the previous suggestion.

### Checking repository branches

Use the optional top-level `question_sources` array in `config.example.toml` for projects that need branch-specific checks. Each entry points to a trusted local Git repository. The question, conversation, selected service names, Jira excerpts and Confluence excerpts are matched against its optional keywords. Up to six entries are selected. Omit the keywords to include a repository on every investigation.

- With a branch, auto triage checks its current revision through the repository’s HTTPS `origin` using existing noninteractive Git credentials. It fetches missing revisions into a private bare cache under `.local/question-sources`. This stores repository content on disk. auto triage does not switch branches or write to the source repository. Use credential-free remote URLs and a Git credential helper.
- Without a branch, auto triage reads the local committed HEAD. A selected snapshot takes precedence over a working copy of the same name in `repos`. Unavailable revisions are reported and ordinary local searches remain available.
- The evidence includes revision labels, selected line ranges and literal match counts. auto triage checks quoted identifiers separately, looks for references to methods and inspects matching ASP.NET controller routes, inherited route prefixes and authorization attributes. Searches are bounded and can miss dynamic calls, generated code and deployment overrides.
- Optional `public_urls` entries identify specific public URL settings in tracked files with simple `KEY=value` syntax. auto triage extracts the hostname only for matching keywords. Never list secrets or private credential settings. A configured URL or a method definition alone cannot establish live traffic.

A manual **Investigate again** request can revisit an existing team question even if the classifier no longer considers it personally directed. Automatic intake still filters unrelated and answered messages. A draft can vary with the evidence, branch revision and model output.

### Optional Confluence evidence for questions

Set `confluence_mcp`, `confluence_base_url` and `confluence_spaces` at the top of the local TOML file, then restart auto triage. Use the HTTPS wiki URL for the same site as the connector. Specify the exact space keys auto triage may read. Confluence can use the same configured Codex `uvx mcp-atlassian` connector as Jira or a separate one. auto triage starts a separate read-only process using its Confluence settings and checks that only `confluence_search` and `confluence_get_page` are exposed.

auto triage prioritizes page links in the question, earlier conversation and descriptions or comments of explicitly referenced Jira tickets. It recognizes standard `/spaces/SPACE/pages/ID` and `/pages/viewpage.action?pageId=ID` links on the configured site. If none resolve in the allowed spaces, auto triage searches for up to five terms grounded in the conversation. It checks up to three pages per investigation. It never follows arbitrary links from a page.

The model and local inbox receive the page title, ID, space, update date and up to 750 characters of page text. Redaction is best effort. Configure only spaces whose contents may be shared with the selected model provider. **Open in Confluence** in the evidence panel opens the source page. auto triage compares documented intent with issue status, code and runtime evidence. Missing access, old pages and conflicting documentation can limit the result. Connector failures leave the other sources available. Use **Investigate again** to refresh an existing question.

### Optional Jira evidence for questions

Set `jira_mcp` to an enabled Codex MCP server name and `jira_project` to an uppercase project key at the top of the local TOML file. Restart auto triage after changing these settings. The supported connector is a locally cached `uvx mcp-atlassian` stdio server with its Jira connection settings in the server environment. The connector must support read-only mode and tool filtering. No credentials belong in auto triage's configuration.

auto triage reads the connector configuration from Codex, passes only its Jira settings to a separate read-only process and checks that only `jira_search` and `jira_get_issue` are exposed. The offline flag prevents package downloads. Jira queries still require network access. auto triage checks up to three distinct ticket keys from the question and its conversation, including links. Exact keys are read directly with comments. Set `jira_linked_projects` to allow explicitly mentioned keys from additional projects. General searches stay within `jira_project` and use short feature terms when no linked ticket is available. A successful direct lookup takes precedence over broader summary matches. For each search auto triage reads up to three matching tickets, requests up to five comments per ticket and includes up to three comment excerpts per ticket. Searches are bounded and may miss older tickets or comments. A failed search is reported in Evidence and does not block the other sources.

Review the data policy for both Jira and your configured model provider. Ticket keys, status, timestamps, summaries and excerpts from descriptions and comments can be stored in the inbox and sent to the model. The draft should distinguish reported work from confirmed behavior in each environment. Use the reanalysis command to refresh evidence. Regenerate reuses existing evidence.

## Optional environment variables

Only configure the integrations you select. Export variables in the process environment or put them in a private `.env` in the repository root. Process values take precedence. Restart after changes.

| Integration | Variables |
| --- | --- |
| OpenAI Responses API | `OPENAI_API_KEY` |
| Microsoft Graph | `MS_CLIENT_ID` |
| Datadog REST | `DD_API_KEY` and `DD_APP_KEY` |
| Application Insights HTTP API | `APPINSIGHTS_TOKEN` |

The Codex CLI, Datadog MCP, Atlassian MCP and Azure CLI paths use their own configured sessions. The default example skips reading `.env`.

## Optional Microsoft Graph connection

1. Use a Microsoft Entra public client app registration with device code authentication enabled. Request delegated Microsoft Graph permissions `User.Read`, `Chat.Read`, `ChatMessage.Send`, `ChannelMessage.Read.All` and `ChannelMessage.Send`. Obtain tenant consent where required. The app acts as the signed-in user.
2. Create the local files once. The commands preserve existing settings.

   ```sh
   mkdir -p .local
   cp -n config.example.toml .local/config.toml
   touch .env
   chmod 700 .local
   chmod 600 .env .local/config.toml
   ```

3. Set `MS_CLIENT_ID` in `.env`. Set `approval_only = false` and `watch_mentions = false` because both settings are Chrome-specific. Set `draft_only = true` to disable delivery or leave it false to allow Graph review and send. Choose a provider. For API mode choose a model supporting [Structured Outputs](https://developers.openai.com/api/docs/guides/structured-outputs) in `.local/config.toml`.
4. Enter the tenant ID, trusted repository paths and channels in the TOML file. From a Teams channel link, use the decoded path segment after `/channel/` as `id`, the `groupId` parameter as `team` and `tenantId` as `tenant`. Omit channel sections for chats only.
5. Run `uv run python -m triage --live` and follow the sign-in instructions printed in the terminal. Restart after configuration changes or if login expires. Keep one live process running per account.

## Review questions

Use the search field to filter the current inbox by sender, message, channel or status. On small screens, select a message to open it and use the back link to return to the list. Expand **Evidence** to inspect the supporting material. The legacy extension directory and login agent identifiers are retained so existing installations keep their pairing and startup behavior.

In Graph mode the worker checks recent one-to-one messages and explicit user mentions in group chats, meetings and configured channels, including thread replies. It skips your messages. OpenAI classifies incoming text before repository or monitoring searches. For questions, Git searches tracked source and Markdown files using literal terms. The model receives matching lines and selected logs to draft up to two sentences. Missing context should lead to a clarification request. Check the evidence and destination, edit the draft and choose **Approve & send**. Channel replies go to the original thread. Chat answers are new messages in the same conversation. Dismiss moves the item to History.

The default Graph scan covers the past 12 hours every 120 seconds after the previous run. It reads the 30 most recent chats (configurable up to 50), up to three pages per chat and five pages per channel with 50 messages per page, plus expanded replies and up to five extra reply pages. Busy conversations, long outages, unsupported cards, implicit mentions and classification errors can cause omissions. There is no full history import. The UI refreshes every minute while idle. Unsaved edits are lost on navigation.

## Configure Codex CLI

Open **Settings** in a Codex inbox. auto triage reads the visible model list and supported reasoning levels from the current ChatGPT session through the local Codex CLI app server. This lookup starts no model turn. Use **Refresh list** after changing accounts. Switching models keeps the selected effort when supported and otherwise selects the new model’s default. Higher effort may increase latency and usage.

**Save settings** checks the combination against the current CLI list before saving it in the local inbox database. If the list is unavailable, the saved settings remain unchanged. The selection applies to subsequent analyses and rewrites and overrides the top-level `codex_model` and `codex_reasoning_effort` defaults in `.local/config.toml`. Existing drafts, active analyses and the global Codex configuration stay unchanged.

## Review drafts

Use **Copy** to copy just the reply, including any edits. For live questions and alerts, optionally enter a note such as “Make it shorter” and select **Regenerate**. This rewrites the draft using the existing evidence without running another investigation or posting to Teams. A successful rewrite replaces the local draft. If generation fails, the previous draft stays available.

## Investigate alerts locally

The example enables local investigation with `approval_only = true`. Set `draft_only = true` to disable all Teams delivery, including question approvals. Both modes block automatic posting. Local alerts use Datadog MCP and optionally Azure CLI. REST and Application Insights log searches are available for questions and rule-based alerts. Newly observed alerts matching exactly one service get a short English draft and supporting evidence under Alerts. Keep the Teams channel open in Chrome. An alert without usable monitoring data stays on hold.

Configure `datadog_mcp`, a fixed `datadog_query` and optional `sources` per service as in [config.example.toml](config.example.toml). Each source names a repository from `repos`. Use specific non-sensitive search terms and paths. auto triage searches committed HEAD and includes matching lines and revisions. The alert time anchors the log window (default 15 minutes, maximum three hours). This mode uses the MCP connector for up to 2,000 matching logs per query.

For dead-letter alerts, configure `services.service_bus` and sign in with Azure CLI. Each target pairs a namespace with its Azure subscription name or ID. The identity needs permission to peek at that subscription's dead-letter queue. auto triage uses only peek, up to 4,000 retained entries. It compares enqueue times and message IDs with processing logs and checks namespace metrics across two windows. This cannot reconstruct entries already removed. Client error counts are aggregate observations. The model receives the title, filtered code lines, resource names, query and summaries. Raw queue bodies, message IDs and raw log lines are excluded from this investigation prompt. Review evidence for sensitive content before configuring a provider.

To refresh specific unsent Chrome questions or alerts using the original messages, run `python -m triage --chrome --reanalyze 1 2 3` with the IDs from the dashboard URLs. This command requires draft-only or approval-only mode and runs without a Teams bridge. A successful replay replaces the saved draft and evidence, including manual edits. Use **Investigate again** for a separate question suggestion. Failed generation leaves the previous draft intact.

### Trace and Kubernetes diagnostics

Enable `deep_analysis` and either `draft_only` or `approval_only` at the top level. Use the per-service fields shown in the example. Set `span_query` to an APM query for the service and relevant environments. It defaults to the log query, whose log-specific filters may not match spans. Set `event_queries` to up to four Kubernetes event searches for the service and known downstream workloads. The default is the service name. The optional `gateway_query` selects proxy access logs by route. The optional `replica_scope` filters the Kubernetes HPA desired replica metric.

auto triage reads up to 40 indexed spans and follows up to 12 distinct trace IDs from log results. When logs have no usable trace IDs it samples up to four traces from the span search, labeled as indirect evidence. Traces may contain multiple failing spans for a single request. A missing span or an empty event search cannot rule out failures. A pod stop near an error is a correlation. Confirm endpoint ownership and traffic draining before concluding that termination caused a failure.

Set an optional per-service `trace_site` such as `datadoghq.eu` to show Datadog links for traces with visible errors. Trace links stay on the local dashboard. The draft provider receives summaries including service names, backend hosts, pod names, event times, durations and response codes. Raw trace payloads and event messages stay out of the prompt. Recovered alerts keep their links and evidence without generating a reply or calling the drafting model. Pending recovery drafts are cleared when the inbox opens. Recovery analysis also uses saved evidence from the matching earlier alert. Replay the trigger before the recovery to refresh both. The dashboard identifies unavailable sources separately from empty searches.

## Configure evidence and alert replies

Use the commented service and rule in [config.example.toml](config.example.toml) as a starting point. Each service matches case-insensitive keywords in the incoming message. For alerts, the first line takes precedence when it matches a service. A longer keyword takes precedence over a shorter one inside it. Use narrow, environment-specific queries. Basic log searches for rule-based alerts cover the preceding 15 minutes and request up to 100 results per provider. The scoped question and local alert paths use the separate limits described above.

- For [Datadog MCP](https://docs.datadoghq.com/mcp_server/), set `datadog_mcp` to an existing OAuth connector name from `codex mcp list` and set `datadog_query` in the same service. No Datadog keys are required. The MCP path never falls back to REST. auto triage starts an ephemeral Codex app-server thread with the read-only profile and no model turn. Each connection enables exactly one read tool from the allowlist of `search_datadog_logs`, `get_datadog_metric`, `search_datadog_spans`, `get_datadog_trace` and `search_datadog_events`. auto triage checks the actual tool list before querying and rejects incomplete or malformed results. This limits auto triage, without changing your account permissions or global Codex configuration. Tested with Codex CLI 0.170.0. The app-server protocol is experimental.
- The [Datadog REST alternative](https://docs.datadoghq.com/api/latest/logs/search-logs-get/) uses `DD_API_KEY`, a log-read scoped `DD_APP_KEY`, `datadog_site` and `datadog_query`.
- [Application Insights](https://learn.microsoft.com/en-us/rest/api/application-insights/query/get) uses the application ID, cloud role name and an Entra bearer token in `APPINSIGHTS_TOKEN` for the Application Insights API. Supply a fresh token and restart when it expires. The query searches traces and exceptions.

### Optional automatic alert rules

For automatic posting, verify the bot's **Sender ID** in the inbox and add that exact value to `chrome_senders` for the channel. The extension checks for visible replies and requires a thread-specific reply control. A missing sender ID blocks automatic replies. A collapsed or incomplete view cannot establish full thread history. Only enable automation after testing the rules in a controlled channel.

Chrome accepts bot posts in configured alert channels. Graph treats root posts in those channels as alert candidates. Start with `auto_reply = false`. Check the sender ID against a trusted notification source and add it to the channel's `senders` list. Use a case-sensitive alert phrase, a specific failure signature and a Python regex with one capturing group for a unique request ID of at least eight characters. The ID must appear in both the card text and log message. Write a short English `reply` describing exactly what the signature proves.

Automatic posting requires `draft_only = false`, `approval_only = false` and `auto_reply = true`. Keep it disabled until the rules have been validated. Automatic posting requires one matching service and rule, consistent correlated log lines, a trusted sender, a positive model assessment, an unchanged source less than 30 minutes old and a thread without replies. Only the configured sentence can be posted. The model can veto a match. These checks cannot guarantee causality. Aggregate alerts without shared IDs remain local. Recent held alerts are checked again after five minutes. Enabling posting can affect recent alerts already in the inbox.

## Data handling and recovery

Chrome mode sends rendered candidate rows to the local server. Run only trusted software on this machine and disable the extension when the service is not in use. The UI listens on loopback without user authentication. Use a trusted single-user machine. Do not expose it through a proxy. When analysis is enabled, Chrome and Graph modes send candidate message text to the selected provider, including direct messages that may turn out to be unrelated. Drafting can include parent text, repository names, paths, code lines and log excerpts. Confirm that these data may be shared before connecting. Basic pattern redaction is incomplete. Responses API calls use `store=False`. Codex calls use `--ephemeral`. Graph credentials stay in memory. Local SQLite files contain plaintext messages, evidence, decisions and delivery state until removed. Keep `.local/` and `.env` private.

The worker retries analysis failures on later scans. A failed or interrupted send needs manual verification in Teams. The app avoids automatic retries after claiming a delivery. Removing the account database clears deduplication history and may cause repeat replies. Disable automatic posting before resetting it.

## Local commit protection

Install Gitleaks 8.30 or later (`brew install gitleaks` on macOS). Create the file printed by `git rev-parse --git-path private-patterns` inside Git's private directory. Add one case-insensitive Python regular expression per line for private names, domains, project keys and identifiers. Lines beginning with `#` are comments. Keep this file local.

In each clone, check for existing hooks before enabling the repository hook with `git config --local core.hooksPath .githooks`. Run `git hook run pre-commit` to check the current index. The hook checks Git identities, staged paths and full staged files. It also checks for copied local credentials and runs Gitleaks offline. Use `git diff --cached --name-only --no-renames --diff-filter=ACMT` to identify a reported file by its position, starting at one.

Missing rules, scanner failures, private files, binary or non-UTF-8 content and submodules block the check. Review the staged diff as well. Local hooks can be bypassed and do not scan commit messages or past commits.

## Development

```sh
uv run python -m unittest discover -s tests -v
uv run ruff check triage tests
uv run ruff format --check triage tests
node --test tests/*.test.cjs
```

The tests require Node.js for the extension and dashboard suites. They use temporary databases and mocked external services. See the Graph references for [chat messages](https://learn.microsoft.com/en-us/graph/api/chat-list-messages?view=graph-rest-1.0), [channel messages](https://learn.microsoft.com/en-us/graph/api/channel-list-messages?view=graph-rest-1.0) and [thread replies](https://learn.microsoft.com/en-us/graph/api/chatmessage-post-replies?view=graph-rest-1.0).
