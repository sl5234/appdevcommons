# AppDevCommons

A collection of common utilities and functionalities for Python applications.

## Installation

```bash
pip install appdevcommons
```

Or from source:

```bash
pip install git+https://github.com/sl5234/AppDevCommons.git
```

## Usage

```python
from appdevcommons import HashGenerator, KMSEncryptor, UniqueIdGenerator, get_logger
```

## Tavily web search (optional)

Install the extra to get the Tavily client:

```bash
pip install "appdevcommons[tavily]"
```

```python
from tavily import TavilyClient

from appdevcommons.services import TavilyService

client = TavilyClient(api_key="...")
results = TavilyService.search("latest AI news", client, max_results=5)
page_markdown = TavilyService.extract("https://example.com", client)
```

## Logging

Structured JSON logging built on Python's standard `logging` module. Every line
is one JSON object. Lines marked sensitive go to a separate folder so you can
keep them away from coding agents like Claude Code.

### Quick start

```python
from appdevcommons import configure_logging, get_logger, trace_context

configure_logging(log_dir="logs", mode="trace", service="billing", env="prod")
logger = get_logger(__name__)

with trace_context():
    logger.info("charged card", context={"amount": 12.5})
    logger.error("card declined", context={"card_number": "4242..."}, sensitive=True)
```

Call `configure_logging` once at startup. If you never call it, `get_logger` uses
the defaults (`./logs`, module mode, `INFO`).

### File layout: module mode or trace mode

| | `mode="module"` (default) | `mode="trace"` |
|---|---|---|
| Normal lines | `logs/<module>.log` | `logs/traces/<YYYY-MM-DD>/<trace_id>.log` |
| Sensitive lines | `logs/sensitive/<module>.log` | `logs/sensitive/traces/<YYYY-MM-DD>/<trace_id>.log` |
| Lines with no trace ID | n/a | `logs/untraced.log` |
| Rotation | daily at midnight UTC | not needed: one file per trace |
| Retention | `retention_days` rotated files | date folders older than `retention_days` are deleted |

- **Module mode**: every function in a module writes to that module's file. Use
  `get_logger(__name__, group="payments")` to have several modules share one file.
- **Trace mode**: everything logged during one trace, across all modules, goes to
  one file. A trace still running after midnight UTC keeps writing to the
  previous day's file. Old date folders are deleted when `configure_logging` runs;
  long-running services should also call `cleanup_expired_traces()` periodically
  (e.g. daily).

### `configure_logging` options

| Option | Default | Meaning |
|---|---|---|
| `log_dir` | `"logs"` | Folder for log files |
| `mode` | `"module"` | `"module"` or `"trace"` |
| `service`, `env` | `None` | Written on every line |
| `level` | `INFO` | Minimum level, e.g. `logging.DEBUG` or `"DEBUG"` |
| `retention_days` | `14` | Days of normal logs to keep |
| `sensitive_retention_days` | `7` | Days of sensitive logs to keep |
| `max_open_trace_files` | `128` | Trace files kept open at once (trace mode) |

### Log calls

Use the standard methods: `debug`, `info`, `warning`, `error`, `exception`,
`critical`. Each also accepts:

| Keyword | Meaning |
|---|---|
| `sensitive=True` | Write the line to `logs/sensitive/` instead of the normal file |
| `event_timestamp=datetime` | When the event happened (naive values are treated as UTC). Defaults to the time the line is logged |
| `context={...}` | Structured fields, written under `"context"` |

### Line format

```json
{
  "log_id": "3f2c...",
  "event_timestamp": "2026-12-19T14:03:22.120Z",
  "log_timestamp": "2026-12-19T14:03:22.123Z",
  "level": "INFO",
  "message": "charged card",
  "trace_id": "9a1b...",
  "request_id": "77de...",
  "service": "billing",
  "env": "prod",
  "logger": "payments.billing",
  "file": "billing.py",
  "function": "charge",
  "line": 42,
  "context": {"amount": 12.5}
}
```

Lines logged with `exc_info=True` or `logger.exception(...)` also have an
`"exception"` field with the stack trace.

### Sensitive data and redaction

- Lines logged with `sensitive=True` go only to `logs/sensitive/`. Files there are
  created readable by the owner only (`0600`, folder `0700`).
- Normal lines are scrubbed as a safety net: emails, `Bearer` tokens,
  `password=`/`token=`/`api_key=` values and card numbers are masked, and
  `context` values under keys like `password`, `token` or `authorization` are
  replaced with `[REDACTED]`. Sensitive lines are written unmasked.
- Redaction catches common patterns only. Mark anything personal or secret as
  `sensitive=True`.

### Passing the trace ID through your application

The trace ID and request ID are kept in `contextvars`. Set them once at the entry
point and every function called afterwards logs with them, without passing them
as arguments.

```python
from appdevcommons import bind_context, get_trace_id, set_trace_id, trace_context

# Entry point: start a trace for the duration of a block (IDs are generated if not given)
with trace_context():
    handle_request()

# Or set it for the rest of the current context
set_trace_id()
```

- **asyncio**: tasks inherit the trace ID automatically.
- **Threads** do not inherit it. Wrap the target with `bind_context`:
  ```python
  executor.submit(bind_context(process_item), item)
  threading.Thread(target=bind_context(worker)).start()
  ```
- **Across services**: send the trace ID as a header and read it on the other side.
  ```python
  # Caller
  requests.post(url, headers={"X-Trace-Id": get_trace_id()})

  # Receiver (e.g. in middleware)
  with trace_context(request.headers.get("X-Trace-Id")):
      ...
  ```
  Trace and request IDs must be 1-128 letters, digits, `-` or `_` (W3C
  `traceparent` values qualify), because trace IDs become file names. Other values
  raise `ValueError`.

`trace_id` identifies a whole flow, possibly across services, and picks the file
in trace mode. `request_id` identifies one request to one service.

### Keeping sensitive logs away from Claude Code

Do this in every project that uses the logger. A permission deny rule alone only
blocks the obvious commands (`cat logs/sensitive/...`); a recursive search such as
`grep -r foo logs/` or a script that opens the file gets past it. Claude Code's
sandbox closes that gap by blocking the files at the OS level for every command
Claude runs.

1. **Keep logs out of git.** Add to `.gitignore`:
   ```
   logs/
   ```

2. **Add the deny rules and turn on the sandbox.** Create or edit
   `.claude/settings.json` in the project root, merging with anything already
   there:
   ```json
   {
     "permissions": {
       "deny": [
         "Read(**/logs/sensitive/**)",
         "Bash(cat *logs/sensitive*)",
         "Bash(head *logs/sensitive*)",
         "Bash(tail *logs/sensitive*)",
         "Bash(grep *logs/sensitive*)",
         "Bash(less *logs/sensitive*)"
       ]
     },
     "sandbox": {
       "enabled": true,
       "allowUnsandboxedCommands": false,
       "filesystem": {
         "denyRead": ["logs/sensitive"]
       }
     }
   }
   ```
   - `Read(...)` stops Claude's file-reading tool; the `Bash(...)` rules are a
     fallback where the sandbox is unavailable.
   - `sandbox.enabled` runs Claude's shell commands in the OS sandbox (macOS
     Seatbelt, Linux bubblewrap). `Read(...)` deny rules are applied there too.
   - `allowUnsandboxedCommands: false` stops Claude from asking to run a command
     outside the sandbox.
   - `denyRead` paths in project settings are relative to the project root. If you
     changed `log_dir`, use that folder plus `/sensitive`.
   - Commit this file so everyone working on the project gets the same protection.

   To protect every project on your machine instead, put the same `permissions`
   and `sandbox` blocks in `~/.claude/settings.json` (a relative `denyRead` path
   there resolves against `~/.claude`, so rely on the `Read(**/logs/sensitive/**)`
   rule or use an absolute path).

3. **Allow the network hosts your project needs.** The sandbox asks before
   commands reach new hosts. To skip the prompts for hosts you use often, add them
   under `sandbox.network.allowedDomains`, e.g.
   `["github.com", "pypi.org", "files.pythonhosted.org"]`.

4. **Check that it is active.** Claude Code picks the settings up within a few
   seconds; restart the session if the project had no `.claude/` folder when the
   session started. Run `/sandbox` in Claude Code to see the sandbox status.

5. **Verify.** In your own terminal (not through Claude), create a test file:
   ```bash
   mkdir -p logs/sensitive && echo canary > logs/sensitive/canary.log
   ```
   Then ask Claude to run `grep -r canary logs/`. It should fail with
   "Operation not permitted". Delete the test file afterwards.

Limits: the sandbox covers Claude's shell commands and the deny rules cover its
file tools. MCP servers and hooks run outside the sandbox, so do not give them
access to the log folder. The sandbox also hides stored credentials such as
`~/.aws` and `~/.ssh` from commands by default; see `/sandbox` and the Claude Code
docs if a command you need loses access.

## Development

See [DEVELOPMENT.md](https://github.com/sl5234/AppDevCommons/blob/main/DEVELOPMENT.md).

## License

This project is licensed under the MIT License - see the LICENSE file for details.
