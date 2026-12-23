# Changelog

All notable changes to this project are documented here. Versions follow [Semantic Versioning](https://semver.org).

## [0.3.3] - 2026-12-23

The agent had only been tried on real Laravel sites. This time it went through its whole cycle on sites built with Astro, Hugo, Jekyll and Eleventy, and these are the faults that came out. If your site is Laravel, nothing changes for you.

### Security

- On Eleventy sites that use the official syntax highlighting plugin, as the official blog starter does, HTML inside a `text` code block came alive on the page instead of being shown. The plugin doesn't escape that language. Those blocks are now written as `plaintext`, which it does escape. If you publish on such a site, update, and change `text` to `plaintext` in the code blocks of the articles the agent has written.

### Fixed

- Hugo: links to addresses with several parameters (`?id=1&page=2`) lost all but the first one. It happens with 0.172.0 and not with 0.145.0.
- Jekyll: the agent didn't know that categories are part of the address of a post, so it looked for the articles in the wrong place, linked to pages that don't exist and never took a new article as published. If you had set `VCA_POST_URL` because of this, it still works.
- Jekyll: a command with a pipe inside a table showed a backslash that wasn't there, and a row with only dashes disappeared.
- Eleventy and other sites with `VCA_SITE_TYPE=markdown`: code with `{#`, as in `${#files[@]}`, stopped the whole site from building if it runs Nunjucks on its Markdown, as the official blog starter does. A draft that contains it is now sent back.

### Added

- `{categories}` in `VCA_POST_URL`: all the categories of a post, in lower case and separated by slashes, the way Jekyll writes them.

## [0.3.2] - 2026-12-22

### Fixed

- The installer stopped halfway ("fallo en la línea 56") if you ran it from `/root`, which is where you land when you log in to a server as root. It happened in 0.3.0 and 0.3.1, both on new servers and when updating. To finish the job, `git pull` and run `deploy/install.sh` again.

### Changed

- CI now installs the agent for real, twice and from `/root`, and checks that the service stays stopped, and says why, until it's configured.

## [0.3.1] - 2026-12-22

Small fixes found while reviewing the code this agent shares with [vertice-linkedin-agent](https://github.com/miguelmartt/vertice-linkedin-agent). To upgrade, `git pull` and run `deploy/install.sh` again. If you come from 0.2.0 or earlier, read the notes of 0.3.0 first: on Laravel sites it fixes a critical vulnerability.

### Fixed

- If GitHub opened the PR but its answer got lost on the way, the agent said that publishing the draft had failed. Now it finds the PR and carries on.
- A job scheduled between 02:00 and 02:59 ran every thirty seconds for half an hour the night the clocks go forward, and twice the night they go back. No default schedule falls in that hour.
- A compressed sitemap, saved as `.gz` or sent that way by the server, was read as empty, so its pages couldn't be linked from the articles.

### Changed

- If a setting is missing or wrong, the service stops and says which one in the log, instead of starting again every thirty seconds forever. Once it's fixed, start it with `systemctl restart vertice-content-agent`.

### Security

- Everything that goes to the log is redacted, tracebacks included. Before, only the error messages that the agent writes itself were.
- Telegram tokens are also redacted when they appear on their own, without the `bot` that precedes them in URLs.
- `.gitignore` covers copies of the configuration, such as `.env.local`, and other usual names for credentials.

## [0.3.0] - 2026-12-22

The agent is no longer only for Laravel: it now writes to Markdown blogs too. And it survives restarts, network failures and changes you make by hand on GitHub, any of which could leave an article stuck.

**If you run it on a Laravel site, update: this version fixes a critical vulnerability** (see Security).

### Upgrading from 0.2.0

```bash
git -C /root/vertice-content-agent pull
bash /root/vertice-content-agent/deploy/install.sh
```

- If `git pull` complains about divergent branches, your clone predates a rewrite of the history on 2026-10-31. Run `git -C /root/vertice-content-agent fetch origin` and `git -C /root/vertice-content-agent reset --hard origin/main` instead.
- **Set `VCA_LOCAL_AREAS`** if you work in specific places (`VCA_LOCAL_AREAS=murcia,cartagena`). The list used to be fixed in the code and now it's empty by default. No other setting changes.
- The database is migrated on the first start. A copy from before is kept as `backups/antes-de-migrar-v0.sqlite3`, and 0.2.0 still works with the migrated one if you need to go back.
- If you had adapted `vca/site.py` or `vca/render.py`, that code now lives in `vca/sites/`. [CONTRIBUTING.md](CONTRIBUTING.md) explains how to write an adapter.

### Added

- **Markdown sites.** `VCA_SITE_TYPE` accepts `astro`, `hugo`, `jekyll` and `markdown`, with settings for folders, URLs, front matter and categories. An optional `vca.json` describes your services and projects.
- **`vca demo`** runs the real agent through a full cycle with no tokens and no network.
- **`/tema <idea>`** turns your own topic into a proposal with its search data. `/ayuda` explains how it works, and the bot registers its command menu.
- **Your edits count.** If you commit to the PR branch, the agent publishes your version instead of its own, and asking for changes starts from your text. If a new draft would lose something of yours, such as the title or an image, it leaves your version alone and tells you. If you merge or close the PR on GitHub, it notices and carries on from there.
- **Work survives restarts.** Tasks wait in a queue on disk, transient failures (network, Telegram, GitHub, Claude's usage limit) are retried with growing pauses, and messages that Telegram couldn't take are sent later.
- **Editorial review** of every draft: keyword missing from the headings, filler phrases, endless paragraphs, missing internal links, a title too close to another article and, for you to confirm, figures that don't come from your data. Improvements also say what changes.
- **More search signals:** pages losing impressions, pages that rank well but get no clicks, articles competing for the same query, and what Google has indexed.
- **Reminders** of undecided proposals, unreviewed drafts and merged articles still not in production. Alerts when Google hasn't crawled an article after a week, or has and won't index it.
- A "✋ No lo publiques" button stops a publication at any point before the merge.
- Daily database backups with rotation, and `vca backup` to make one while the service runs.
- A warning two weeks before the GitHub token expires.
- New settings: `VCA_LOCAL_AREAS`, `VCA_COOLDOWN_DAYS`, `VCA_REMIND_DAYS`, `VCA_MERGE_METHOD`, `VCA_REQUIRE_CI` and `VCA_BACKUPS`.

### Changed

- Improving an article keeps what the agent can't write: images, embeds, components and shortcodes, code blocks with a title or highlighted lines, admonitions, extra fields of the registry or the front matter, and extra parameters and sections of a Blade view. If it would break something, such as a footnote or a template expression in the middle of a sentence, it leaves the article alone and says why.
- The review message, the preview and the PR show everything that gets published: the excerpt, the keywords and the closing line were only in the diff.
- A topic you rejected or let expire, and an article changed recently, aren't proposed again for four weeks.
- `vca plan`, `vca learn` and `vca report` are handed to the service if it's running, so they never clash with it.
- `vca check` also reports whether articles are where it expects them, whether the bot can be added to groups and when the GitHub token expires.
- Expected failures (configuration, network, permissions) are one readable line in the console instead of a traceback.

### Fixed

- An error from Claude, or a network failure while drafting or publishing, left the proposal stuck with no buttons.
- Restarting the service lost the queued work, and a Telegram failure at the moment of approving lost the approval.
- A draft whose PR had been merged by hand stayed "to review" forever, publishing it failed with an empty git error, and discarding it worked even though the article was already in `main`.
- Improving an article dropped the `#anchor` and the `?query` of its internal links.
- An improvement overwrote whatever had changed in that article in `main` since the agent read it.
- "Request changes" followed by `/cancelar` didn't bring the draft's buttons back.
- If GitHub refused to close the PR of a discarded draft, only the log said so.
- An improvement that kept its headline was reported as live before being deployed. The agent now looks for sentences that only the new version has.
- If deleting the branch failed after a merge, the article was never marked as merged.
- One Search Console error left the rest of the articles unmeasured.
- A response cut off halfway counted as an unexpected error instead of being tried again.
- The same topics came back week after week, and articles published days earlier were proposed for improvement.
- A NUL character in the model's text broke the draft.
- The log grew by one line every two minutes for no reason.

### Security

- **Fix (critical):** code injection through the metadata of a draft on Laravel sites, in 0.1.0 and 0.2.0. The title, the description, the keywords and the closing line go to the template as parameters, and PHP tags in them weren't rejected. A model steered by a manipulated search query could have used them to run code in the site's CI, which starts when the PR is opened, and in production if you published the article. These fields can no longer contain `<`, `>`, `@`, `{` or `}`.
- Markdown output gets the same treatment as Blade: everything that HTML, MDX, Hugo shortcodes or Liquid could interpret is stored as entities, and a final check rejects what is left outside the code. In Jekyll and Eleventy, which also process code blocks, template syntax is rejected there too.
- Titles and descriptions of Markdown sites can't contain `<`, `>`, `{`, `}` or straight double quotes, because templates often print them unescaped.
- Pushing to a PR branch only works if it's still where the agent last saw it, so a commit of yours can't get lost. A branch with commits that the agent hasn't read is never overwritten.
- Commits, merges and PRs written by the agent can't close issues or mention anyone, not even with `GH-1`.
- Files created by the `vca` shortcut are readable only by the service user, like the ones the service creates.
- CI also runs ruff with its security rules, mypy in strict mode, ShellCheck and the demo, on Python 3.9 to 3.14.

## [0.2.0] - 2026-10-31

First public release, after an independent security review.

### Security

- **Fix (critical):** Blade directive injection. Model text with an accented letter right before `@` (`está@php(...)`) or with a Blade comment (`{{-- --}}php(...)`) got past the old escaping and compiled into PHP. All text now has `@`, `{` and `}` encoded as HTML entities. Code blocks no longer use `@verbatim`. A final check rejects any Blade syntax outside the template, and `keywords` are validated too.
- **Fix:** the worker thread could die silently if Telegram failed while an error was being reported, and so could the bot thread on an unexpected response. Both now survive. If a thread dies anyway, the service exits so systemd restarts it.
- **Fix:** the bot now checks the sender as well as the chat.
- **Fix:** subprocesses get a minimal environment. PHP and git no longer see the agent's tokens, and Claude Code only gets `CLAUDE_*` variables (never `ANTHROPIC_API_KEY`).
- **Fix:** the merge is pinned to the commit whose CI was checked.
- **Fix:** a "Publish" button from an earlier draft no longer publishes a newer one.
- **Fix:** `Authorization` is dropped on redirects to another host or to `http`, and more token formats are redacted from errors.
- **Fix:** the model's `intent` is validated and escaped. Telegram attributes are escaped with quotes. AI text in PR bodies can't @mention GitHub users.
- External links get `rel="nofollow noopener noreferrer"` and their domains are listed for review.
- Hardened systemd unit (capabilities, syscalls, namespaces, `NoExecPaths`, read-only Claude Code binary, `UMask=0077`).
- The `vca` shortcut reads the config with `--env-file` as data instead of sourcing it with bash. The installer enforces `root:vca 0640` on it.
- CI: `persist-credentials: false`, timeouts and Dependabot for the pinned actions.

### Changed

- Owner-specific values are now settings:
  - `VCA_BRAND`, `VCA_OWNER` and `VCA_AUTHOR` (used in the prompts) are required;
  - `VCA_GITHUB_REPO`, `VCA_GSC_SITE` and `VCA_SITE_URL` have no defaults;
  - `VCA_DEPLOY_COMMAND` is new.
- CI is read through GitHub Actions when the token can't read check runs (fine-grained tokens don't support Checks).
- `vca check` verifies that CI can be read. `vca check --claude` makes one real call.

## [0.1.0] - 2026-10-31

- First version: research (Search Console and Google autocomplete), weekly plan, drafts with Claude Code, PRs, CI watch, merge, live check, measurement and learning, monthly services report, Telegram bot, systemd installer.
