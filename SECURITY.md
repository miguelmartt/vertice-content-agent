# Security

## Reporting a vulnerability

Please report it privately through GitHub: **Security → Report a vulnerability** on this repository. Don't open a public issue, and don't include real tokens, chat ids or hostnames in the report.

You'll get an answer within a week. Fixes are released as a new version and noted in [CHANGELOG.md](CHANGELOG.md).

## Threat model

The agent holds several secrets and writes code that ends up running on a production web server, so it is built around these assumptions.

### Untrusted input

- **Search data.** Search Console queries and Google autocomplete suggestions can be influenced by anyone.
- **Model output.** Claude's plans and drafts can be steered by that data (prompt injection) or simply be wrong.
- **Telegram updates.** Anyone can message the bot.
- **The website repository.** The agent runs PHP code from it (the registries of a Laravel site), but doesn't trust it with its secrets. Whoever can write to the repository can already change the site, so its articles are kept as they are.

### What protects what

| Risk | Mitigation |
|---|---|
| A draft injects Blade or PHP into the site (code execution in CI and production) | The model returns content blocks, never HTML. All text is HTML-escaped and `@`, `{`, `}` are encoded as entities (`vca/sites/laravel.py`). Titles, descriptions, keywords and the closing line are parameters of the template and can't be encoded, so they can't contain `@`, `{`, `}`, `<` or `>` at all. A final check rejects any Blade syntax outside the fixed template. Internal links are only emitted for existing paths made of `[a-z0-9/-]`. |
| A draft injects HTML, MDX, shortcodes or Liquid into a Markdown site (code execution in the build, scripts in the page) | Same approach (`vca/sites/markdown.py`): `<`, `>`, `&`, `{`, `}`, `~` and `\|` are encoded as entities, the rest of the Markdown syntax is escaped, and the first character of a block can't start anything else (a heading, a directive, an `import`). A final check rejects what is left outside the code. Code blocks can't contain `{{<` or `{{%` in any generator, nor `{{` or `{%` in the ones that process Liquid there. Titles and descriptions can't contain `<`, `>`, `{`, `}` or `"`. |
| A draft adds spam or phishing links | External links must be plain `https://` URLs, and their domains are listed in the Telegram review and in the PR. On Laravel sites they also get `rel="nofollow noopener noreferrer"`, which Markdown links can't carry. |
| Someone else drives the bot | Updates are only handled when both the chat and the sender are `VCA_TELEGRAM_CHAT_ID` (your private chat). Everything else is ignored. |
| Something gets published that you didn't review | The Telegram message, the preview and the PR show every piece of text that gets published. The "Publish" button carries a fingerprint of the draft it was sent with, so an old one does nothing. The merge is pinned to the commit whose CI was checked (`sha` in the merge call). You can stop a publication until GitHub starts merging it. |
| The agent overwrites something you did by hand | Before rebuilding a branch it checks whether the last commit is its own. If it isn't, it publishes your version, and it refuses to go on if the PR touches anything else. Asking for changes starts from your text, and if that would lose your title, your metadata or an image, it leaves your version alone. It doesn't overwrite a branch with commits it hasn't read, nor replace an article that has changed in `main` since it read it. Pushes only work if the branch is still where it last saw it (`--force-with-lease` with the expected commit). |
| Secrets leak to other programs | PHP (which loads the site's registry files) and git get a minimal environment with no agent tokens. Git gets its own token through an extra header scoped to `https://github.com/`. Claude Code only gets `CLAUDE_*` variables, never an API key. |
| Secrets leak in logs or messages | Error messages and everything that goes to the log, tracebacks included, are redacted (Telegram, GitHub, Claude and Google token formats, `Authorization` headers). `Authorization` is not forwarded on redirects to another host or to `http`. |
| The model gets tools | Claude Code runs with `--tools ""`, no MCP, no user or project settings, no session persistence and in an empty working directory. |
| The service is compromised | systemd sandbox: dedicated user, read-only system, writes only to its state folder, `NoExecPaths` on that folder except the Claude Code binary (which is read-only), no capabilities, restricted syscalls, address families and namespaces. `systemd-analyze security vertice-content-agent` rates it 1.5 (OK) on AlmaLinux 9. |
| The config file is interpreted as code | `/etc/vertice-content-agent/env` is `root:vca 0640` and is read as data by systemd and by `python -m vca --env-file`, never sourced by a shell. |

### Least-privilege credentials

- **GitHub:** a fine-grained token for one repository, with Contents and Pull requests read and write, and Actions, Commit statuses and Metadata read. Give it an expiry date: the agent warns you two weeks before.
- **Search Console:** OAuth with the read-only scope `webmasters.readonly`.
- **Claude:** a subscription token from `claude setup-token`, with a daily call cap enforced by the agent.
- **Telegram:** a bot token used only for long polling. No webhook and no open port. Disable groups in @BotFather with `/setjoingroups`: the bot ignores them, but it has no business there.

### Optional: block private networks

The agent only talks to public hosts. If the server has internal services you don't want it to reach, add a drop-in with `systemctl edit vertice-content-agent` (the installer doesn't touch it). Check first that your DNS resolver isn't in one of those ranges:

```ini
[Service]
IPAddressDeny=10.0.0.0/8 172.16.0.0/12 192.168.0.0/16 169.254.0.0/16 fc00::/7 fe80::/10
```

### Known limits

- **Contents write lets the token push to `main`.** The agent only pushes `contenido/<slug>` branches and merges through the API. If your account can bypass branch protection, a stolen token could still push to `main` directly. Protect `main` with a ruleset that requires a pull request and passing checks, without bypass, if that matters to you.
- **The draft review is a human step.** The preview is sent as an HTML file to read on your phone, and the PR shows the exact file. Read the PR diff for anything unusual before you tap "Publish", and keep in mind that your site's CI runs on the PR before you do.
- **Backups hold the same data as the database:** search queries, drafts and messages, but no tokens. They stay in the state folder, readable only by the service user.
- **Google autocomplete has no official API.** The agent uses the public suggest endpoint at a low rate.
