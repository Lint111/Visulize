# Security Policy

## Supported Versions

| Version | Supported |
|---------|-----------|
| 1.0.x   | ✅        |

## Reporting a Vulnerability

If you discover a security vulnerability in Visulize, please report it responsibly:

1. **Do not** open a public GitHub issue.
2. Open a [GitHub Security Advisory](https://github.com/Lint111/Visulize/security/advisories/new) (preferred), or
3. Email the maintainers directly via the contact listed on the GitHub profile.

Please include:
- A description of the vulnerability and its potential impact
- Steps to reproduce (proof-of-concept if possible)
- Any suggested mitigations

We aim to respond within **7 days** and will work with you to coordinate a fix and disclosure timeline.

## Security Model

Visulize is a **local MCP server** designed to run on your own machine as your own user account. It is not intended to be exposed to the internet.

### Trust boundaries

- **MCP clients** (Claude Code, etc.) are considered **trusted** agents that interact with the server via stdio.
- **Video content** (transcripts, subtitles, metadata) is **untrusted** — it may contain adversarial text aimed at manipulating AI agents (prompt injection). The server itself does not execute or evaluate this content; only the AI agent does.
- **File system access** is restricted: frame-processing and file-submission tools only accept paths inside `VISULIZE_DATA_DIR`. Paths outside this directory are rejected with an error.

### What the server does NOT do

- It does not expose any network port (stdio transport only).
- It does not authenticate or authorise callers beyond the OS-level stdio connection.
- It does not execute arbitrary code from video content.
- It does not transmit data to external services (all ML models run locally). The optional `YTDLP_COOKIES` feature only passes your existing browser cookies to yt-dlp for authenticated downloads.

### Known limitations

- No rate limiting — a misbehaving MCP client can submit many jobs.
- No disk-space quota — large videos can consume significant storage.
- The `cancel_job` tool sends `SIGTERM` to child processes by PID, which relies on PIDs not being reused between registration and cancellation.
