# Contributing

Issues and pull requests are welcome.

## Ground rules

- **Standard library only.** The agent runs on a stock VPS Python (3.9 on AlmaLinux 9) with no virtualenv. Don't add dependencies.
- **Python 3.9 compatible.** CI runs the suite from 3.9 to 3.14. Watch for 3.10+ APIs (`match`, `X | Y` outside annotations, `Path.write_text(newline=...)`, `zip(strict=...)`).
- **Human in the loop.** Nothing reaches the website without a button press in Telegram. Keep it that way: new actions that change the website repo, GitHub or the Telegram chat need an explicit confirmation step.
- **Treat model output and search data as untrusted.** Anything that ends up in the website goes through its adapter in `vca/sites/` and its `check`. Don't write raw model output to disk.
- **Comments, prompts and the bot's texts are in Spanish.** This guide, the security policy and the changelog are in English. Changes to the README go in both languages.

## Local development

```bash
python -m unittest discover -s tests -t .
python -m vca demo
bash -n deploy/install.sh
```

The tests need no network and no tokens. They use fakes for Telegram, GitHub, Search Console and Claude, and real git and HTTP against local repositories and servers. Tests that call PHP are skipped when `php` is not on the `PATH`.

CI also runs [ruff](https://docs.astral.sh/ruff/) and [mypy](https://mypy.readthedocs.io), configured in `pyproject.toml`. The pinned versions are in `.github/workflows/ci.yml`:

```bash
uvx ruff@0.17.6 check .
uvx mypy@2.4.1
```

To try the research step against your own Search Console property without Telegram or Claude:

```bash
python -m vca --env-file my.env research --limit 20
```

## Map of the code

| Module | What it does |
|---|---|
| `app.py`, `core.py`, `tasks.py`, `scheduler.py` | The service: loop, queue with retries, messages, schedules |
| `bot.py`, `cards.py`, `telegram.py` | Telegram: commands and buttons, texts, API |
| `planning.py`, `research.py`, `signals.py`, `suggest.py`, `gsc.py` | Research and weekly plan |
| `writing.py`, `drafts.py`, `editorial.py`, `llm.py`, `schemas.py`, `prompts/` | From an approved proposal to a validated draft |
| `publishing.py`, `github.py` | Branch, PR, CI, merge and live check |
| `measuring.py`, `learning.py`, `reporting.py` | Measurements, weights, reminders, monthly report |
| `sites/` | One adapter per website format |
| `article.py`, `markup.py` | Reading what is already published |
| `db.py`, `config.py`, `http.py`, `util.py` | Storage and migrations, settings, HTTP client, helpers |

A change to the database schema is a new entry in `MIGRATIONS` (`vca/db.py`), never an edit to `SCHEMA` or to an existing one.

## Adding a site format

If your site keeps its posts in Markdown files, you probably only need settings: see "Your site" in the [README](README.md). A new generator with its own defaults is a `Preset` in `vca/sites/markdown.py`, plus its name in `SITE_TYPES` (`vca/config.py`).

For anything else, write a subclass of `Site` (`vca/sites/base.py`), which already handles git, branches and hand edits. It has to say:

| Method | What it returns or does |
|---|---|
| `load()` | What is published: posts, categories, services, projects and linkable pages (`SiteData`) |
| `article_path(slug, day, category)`, `path_of(slug)` | Public path of a post: the one it would have, and the one of a post already written |
| `files(slug, kind, day)` | Files of the repository that a post touches |
| `read_article(slug)`, `read_branch(branch, slug)` | The post as text, from the working copy and from the PR branch (`Article`). What a draft can't express goes in `kept` and is put back as it was; what a rewrite would break goes in `unsupported`, and then the post isn't improved |
| `source(slug)` | Everything written about a post, as is. It's used to notice that it has changed in the meantime |
| `check(draft, data)` | Errors that stop a draft from being written in this format |
| `write_article(slug, draft, entry, kind, data)` | Writes the post and returns the files it changed |
| `check_branch(branch, slug)`, `adopt(branch, slug, kind, day)` | Accept a post edited by hand in the PR |
| `besides_text(ref, slug)` | Everything about the post in a branch or a commit except its text and its dates. It's used to notice that you've changed more than the text in the PR: asking for changes would lose it |
| `unsupported(post)`, `prompt_rules()`, `lint(paths)` | Optional: the `unsupported` of a published post, rules for the prompt, and a quick syntax check |
| `own_metadata` | Optional: `("seoTitle", "cta")`, or the one that your format publishes, so that it's shown when reviewing |

Then add it to `build_site` in `vca/sites/__init__.py`.

**The escaping is the important part.** List everything the format can execute or interpret, encode it, and make `check` reject whatever is left. Test it with hostile text in every block and field, like `PAYLOADS` in `tests/test_laravel.py` and `tests/test_markdown.py`.

## Reporting security issues

Please don't open a public issue. See [SECURITY.md](SECURITY.md). Never include real tokens, chat ids or hostnames in issues, pull requests or test fixtures.
