# vertice-content-agent

[![CI](https://github.com/miguelmartt/vertice-content-agent/actions/workflows/ci.yml/badge.svg)](https://github.com/miguelmartt/vertice-content-agent/actions/workflows/ci.yml)
[![Release](https://img.shields.io/github/v/release/miguelmartt/vertice-content-agent)](https://github.com/miguelmartt/vertice-content-agent/releases)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)

[Leer en español](README.es.md)

A content agent for your blog. It runs on your VPS as a systemd service, researches what people search for, drafts articles with Claude Code and asks for your approval on Telegram before anything gets published.

It works with blogs that live in a GitHub repository: Markdown posts (Astro, Hugo, Jekyll and similar) or a Laravel site with a PHP registry and Blade views. I built it for the [VérticeDev](https://verticedev.es) blog, where it has been running since October 2026. The bot, the prompts and the articles it writes are in Spanish.

- **Researches** every Monday what people search for: 90 days of real Search Console queries, Google autocomplete, which pages are losing impressions, which rank well but get no clicks, and which ones Google hasn't indexed.
- **Proposes** three topics a week: improvements to articles that already get impressions, and new articles with demand that relate to one of your services. Every proposal comes with its numbers and an angle only you can bring. You can also ask for your own topic with `/tema`.
- **Drafts** with Claude Code on your subscription, not the API. It validates the draft, writes it in your site's format and opens a PR. You get a preview to read on your phone, with a list of what to check.
- **Publishes** when you tap "Publicar": it rebuilds the branch on top of the current `main`, waits for green CI and merges. If you edit the PR by hand, it publishes your version. You still run the deploy yourself.
- **Learns** by measuring each article in Search Console at 14, 28 and 56 days, and from what you approve, reject and comment.
- **Reviews your services** on the 1st of every month: which services get searches, which don't, and what demand none of them covers.

Python standard library only (3.9+), SQLite and Telegram long polling: no dependencies and no open ports.

## Try it in a minute

You need Python 3.9+ and git. No tokens and no network:

```bash
git clone https://github.com/miguelmartt/vertice-content-agent.git
cd vertice-content-agent
python -m vca demo
```

Or in one line with [uv](https://docs.astral.sh/uv/): `uvx --from git+https://github.com/miguelmartt/vertice-content-agent vca demo`.

It runs the real agent through a full cycle on a throwaway Markdown blog, with Telegram, Search Console, GitHub and Claude simulated, and prints every message you would get: plan, draft, PR, merge, production and measurement. This is a proposal:

```
│ Artículo nuevo · Sistemas
│ Copias de seguridad en un VPS: qué copiar y cada cuánto
│ 🎯 copias de seguridad vps · intención informativa
│ 📊 GSC 90 días: 310 impr. · 2 clics · pos. 14,2 · autocompletado: 3 veces
│ 💡 La rutina real con la que Vigía comprueba las copias cada noche
│ 🧩 Qué hay que copiar; Cada cuánto; Dónde guardarlas; Cómo comprobar que sirven
│ Por qué: 310 impresiones en posición 14 y ningún artículo que responda.
│ [✍️ Redactar]  [💬 Ajustar]
│ [🗑 Descartar]
```

## How it works

```
Monday 08:00 ─ research ─ Search Console + autocomplete + index status → scored candidates
              └ plan ──── Claude picks 3 data-backed topics → Telegram [Draft] [Adjust] [Reject]
Draft ─────── Claude writes content blocks (not HTML) → validation → your site's format → PR → Telegram
              [Publish] [Request changes] [Discard]
Publish ───── branch rebuilt on main with today's date → green CI → merge of the reviewed commit
every 15 min ─ is it live? was the PR merged or closed by hand?
every day ─── measure at 14, 28 and 56 days → adjust the weights; reminders; backup
1st of month ─ services report + learning memo
```

Work waits in a queue stored on disk. If the server restarts halfway through a draft, the agent picks it up again; if the network, Telegram, GitHub or Claude fail, it retries with growing pauses and tells you once.

### What "learning" means here

No model is trained. There is an improvement loop with three parts:

1. **Weighted scoring.** Each keyword gets signals between 0 and 1: impressions, position opportunity, autocomplete demand, fit with a service, whether an article already covers it, falling pages, low click-through rate and intent (commercial, comparison, local). The score is the weighted sum.
2. **Outcome-based updates.** At 28 and 56 days after publishing, the agent compares what it predicted with what Search Console measured and updates the weights with gradient descent: signals that were right gain weight. With little traffic, the first useful updates take two or three months.
3. **Your decisions.** What you approve and reject, by category, intent and kind, multiplies the score. Rejection reasons and your comments on drafts go into a monthly memo that Claude summarises and that is used when planning.

A topic you rejected or let expire, or an article changed recently, is left alone for four weeks (`VCA_COOLDOWN_DAYS`).

### What it doesn't do

- It never publishes without your tap.
- It doesn't deploy or touch the production folder of the site: it works on its own clone.
- It doesn't change your services: it only comments on them in the monthly report.
- It is told not to make up numbers or experiences: whatever it needs from you, it asks in the draft. Read the draft anyway.

## Your site

Set `VCA_SITE_TYPE` to your format:

| `VCA_SITE_TYPE` | Post files | URL of a post |
|---|---|---|
| `astro` | `src/content/blog/{slug}.md` | `/blog/{slug}/` |
| `hugo` | `content/posts/{slug}.md` | `/posts/{slug}/` |
| `jekyll` | `_posts/{date}-{slug}.md` | `/{categories}/{year}/{month}/{day}/{slug}.html` |
| `markdown` (Eleventy, Next…) | `content/blog/{slug}.md` | `/blog/{slug}/` |
| `laravel` (default) | `app/Support/Blog.php` and `resources/views/blog/{slug}.blade.php` | `/blog/{slug}` |

Astro, Hugo, Jekyll and Eleventy have been tried with real builds (Astro 7.4, Hugo 0.172, Jekyll 4.4 and Eleventy 3.1). Next hasn't.

If your Markdown site differs from those defaults:

| Variable | What it changes | Example |
|---|---|---|
| `VCA_CONTENT_DIR` | Folder with the posts, subfolders included | `src/content/articles` |
| `VCA_CONTENT_FILE` | File name of new posts | `{slug}/index.md` |
| `VCA_POST_URL` | URL pattern: `{slug}`, `{date}`, `{year}`, `{month}`, `{day}`, `{category}` or `{categories}` (all of them, the way Jekyll writes them) | `/articles/{slug}/` |
| `VCA_FRONT_MATTER` | Front matter key for each field: `title`, `description`, `date`, `modified`, `category`, `excerpt`, `keywords` | `date=published,category=tags` |
| `VCA_FRONT_MATTER_EXTRA` | Fixed keys for new posts, as JSON | `{"author": "Ana"}` |
| `VCA_CATEGORIES` | Allowed categories. By default, the ones your posts already use | `Business,DevOps` |

It reads YAML and TOML front matter and keeps every key and comment it doesn't know. When it improves an article, what it can't write stays as it was: images, embeds, components, shortcodes, diagrams, admonitions, block formulas and code with a title or highlighted lines. If the text has something that a rewrite would break, such as footnotes, inline HTML, inline formulas, task lists or template expressions, it doesn't improve that article. If you ask for it, it tells you why.

The rest is rewritten in plain Markdown, so an improved article loses its italics, its horizontal rules and the alignment of its tables, and nested lists become flat. On Jekyll, code with a pipe inside a table becomes plain text. You see it in the PR before publishing.

Markdown sites have no list of services, so describe them in a `vca.json` file at the root of the site's repository. It's optional, but the plan and the monthly report are much better with it:

```json
{
  "services": [
    {"slug": "backups", "name": "Managed backups", "description": "Off-site backups for small teams", "url": "/services/backups/"}
  ],
  "projects": [
    {"slug": "acme", "name": "Acme", "description": "Stock control for a restaurant", "url": "/projects/acme/"}
  ]
}
```

A Laravel site has to store its blog the way VérticeDev does: a private `posts()` method and a `CATEGORIES` constant in `app/Support/Blog.php`, `Services` and `Portfolio` registries next to it, and one view per article that extends `layouts.article`.

Have CI build the site on every PR, so a broken article never reaches `main`. If yours has none, set `VCA_REQUIRE_CI=0`.

For any other structure, write an adapter: [CONTRIBUTING.md](CONTRIBUTING.md) explains how.

## Setup

### 1. On your computer

1. **Telegram bot.** Create it with @BotFather and keep the token. Send `/setjoingroups` to @BotFather and choose *Disable*: the bot only talks to you. Message your bot privately and get your id from `https://api.telegram.org/bot<TOKEN>/getUpdates` (`message.chat.id`).
2. **Claude Code.** `claude setup-token` creates a long-lived token for your subscription: that's `CLAUDE_CODE_OAUTH_TOKEN`.
3. **Search Console.** In Google Cloud, create an OAuth client of type "Desktop app", enable the Search Console API and set the publishing status to "In production" (in "Testing", the token expires after 7 days). Then:

   ```bash
   python -m vca gsc-auth --client-secrets path/to/client.json
   ```

   Sign in with the owner account. It prints the three `VCA_GSC_*` variables, with read-only access.
4. **GitHub.** Create a fine-grained token for your site's repository only, with Contents and Pull requests read and write, and Actions, Commit statuses and Metadata read. Give it an expiry date: the agent warns you two weeks before. Fine-grained tokens don't support Checks, so the agent reads CI through Actions.

### 2. On the VPS (as root)

```bash
git clone https://github.com/miguelmartt/vertice-content-agent.git /root/vertice-content-agent
bash /root/vertice-content-agent/deploy/install.sh
runuser -u vca -- env HOME=/var/lib/vertice-content-agent bash -c 'curl -fsSL https://claude.ai/install.sh | bash'
nano /etc/vertice-content-agent/env      # your details, tokens and VCA_SITE_TYPE
bash /root/vertice-content-agent/deploy/install.sh   # checks everything and starts the service
vca check --claude                       # optional: one real call to Claude
journalctl -u vertice-content-agent -f
```

The installer creates the `vca` system user, copies the code to `/opt/vertice-content-agent`, keeps state in `/var/lib/vertice-content-agent` (SQLite and its clone of the site) and sandboxes the service. It won't start until `vca check` passes. If you change the settings later, run `systemctl restart vertice-content-agent`: if something is missing, the service stops and the log says what. It's tested on AlmaLinux 9; any systemd distribution with Python 3.9+ should do.

To try it without opening PRs, set `VCA_DRY_RUN=1`: Telegram works, but no branches are pushed.

### Updating

```bash
git -C /root/vertice-content-agent pull
bash /root/vertice-content-agent/deploy/install.sh
```

The database is migrated on the first start, after saving a copy in `/var/lib/vertice-content-agent/backups`. Each version's notes are in the [changelog](CHANGELOG.md).

Claude Code doesn't update itself here, because the service can't write to its own binary. To update it, run its installer again (the `runuser` line above) and then `vca check --claude`.

### Backups

Every day the agent saves a copy of its database in `/var/lib/vertice-content-agent/backups` and keeps the last 7 (`VCA_BACKUPS`). `vca backup` makes one now. To restore one:

```bash
systemctl stop vertice-content-agent
cd /var/lib/vertice-content-agent
rm -f vca.sqlite3-wal vca.sqlite3-shm
install -o vca -g vca -m 0600 backups/vca-2027-01-15.sqlite3 vca.sqlite3
systemctl start vertice-content-agent
```

## Telegram commands

| Command | What it does |
|---|---|
| `/plan` | Open proposals and drafts, with their buttons |
| `/tema <idea>` | Propose your own topic: it looks for data and sends you the proposal |
| `/investigar` | Research and plan now |
| `/estado` | What it's doing and what's pending |
| `/aprendizaje` | Weights, preferences and memo |
| `/informe` | Services report now |
| `/cancelar` | Forget the reply it was waiting for |
| `/ayuda` | How it works |

## Command line

On the VPS, the installer adds a `vca` shortcut that runs as the service user with its configuration:

```bash
vca check            # configuration and connections (--claude: also one real call)
vca status           # status and weights
vca research         # candidates in the console, no Claude or Telegram
vca plan             # plan now
vca learn            # measurements, reminders and backup now
vca report           # services report now
vca backup           # copy of the database, also while the service runs
```

If the service is running, `plan`, `learn` and `report` are handed to it. On your computer, use `python -m vca --env-file my.env <command>` from the repository folder.

## Settings

The required ones are in [`.env.example`](.env.example). These are optional:

| Variable | Default | What it does |
|---|---|---|
| `VCA_PROPOSALS_PER_WEEK` | `3` | Topics in the weekly plan |
| `VCA_PLAN_SCHEDULE` | `mon 08:00` | When it plans |
| `VCA_LEARN_SCHEDULE` | `07:30` | When it measures, reminds and backs up |
| `VCA_REPORT_SCHEDULE` | `1 09:00` | When it sends the monthly report |
| `VCA_SEEDS` | – | Extra topics to expand in autocomplete, separated by commas |
| `VCA_LOCAL_AREAS` | – | Places you work in. Only searches that name them count as local |
| `VCA_COOLDOWN_DAYS` | `28` | Days before proposing again a rejected or expired topic, or a recently changed article |
| `VCA_REMIND_DAYS` | `3` | Days before reminding you of what is waiting for you. `0` turns it off |
| `VCA_MIN_WORDS` | `900` | Minimum length of a draft |
| `VCA_MODEL_PLAN`, `VCA_MODEL_DRAFT` | `sonnet` | Claude model for planning and for writing |
| `VCA_LLM_MAX_CALLS_PER_DAY` | `20` | Daily cap of calls to Claude |
| `VCA_MERGE_METHOD` | `merge` | `merge`, `squash` or `rebase` |
| `VCA_REQUIRE_CI` | `1` | `0` merges without CI if the repository has none |
| `VCA_BACKUPS` | `7` | Daily database copies to keep. `0` turns them off |

## Security

The agent treats everything the model writes and everything it reads from Google as untrusted: a piece of text could try to sneak into the article. So:

- **The model never writes HTML or Blade.** It returns content blocks, with nothing but bold, inline code and links in the text, and the agent turns them into your site's format, with everything that a template engine, MDX or a shortcode could interpret stored as HTML entities. Readers see the same thing. A final check rejects the draft if any of that syntax is left in the text.
- **Claude has no tools**: no file, network or shell access, in an empty folder and with only its own token.
- **Each process gets the minimum.** PHP never sees a token, and git only gets the GitHub one, which it needs to push the branch. Claude never receives an API key, so it always uses your subscription.
- **Only you** can use the bot: your user, in your private chat with it.
- **Nothing is merged without you.** Each "Publish" button is tied to its draft, and the merge only happens on the commit whose CI passed.
- **A sandboxed systemd service**: it can only write to its state folder, can't execute anything from it except Claude Code, and can't modify that binary.

Full threat model and how to report a vulnerability: [SECURITY.md](SECURITY.md).

## Known limits

- The interface, the prompts and the articles are in Spanish. Another language means translating `vca/prompts/` and the bot's texts.
- Google autocomplete has no official API: it gives demand signals, not volumes. The agent makes at most 300 requests a week, with pauses, and if Google throttles it (429) it stops until the next week.
- Claude Code uses your subscription's quota. A weekly plan plus one draft take about 2 or 3 calls. If you hit the limit, the agent waits and retries.
- With little traffic, outcome-based learning is slow. Until there's data, the default signals and your decisions drive the scoring.
- It can't request indexing for you: Google has no API for that. It tells you when a page needs it.

## Development

```bash
python -m unittest discover -s tests -t .
```

The tests need no network and no tokens: they run the whole agent with fakes, and git and the HTTP client against local repositories and servers. [CONTRIBUTING.md](CONTRIBUTING.md) has a map of the code and explains how to add a site format.

## License

[MIT](LICENSE) © 2026 VerticeDev
