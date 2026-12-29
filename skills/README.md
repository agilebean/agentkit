# Skills

A documentation map for every skill Chaehan owns. Two families exist, and only
the first is ours to edit.

| Family | Lives in | Edited |
|---|---|---|
| This repo, one folder per skill, symlinked to `~/.agents/skills/<name>` | `agentkit/skills/<name>/` | yes, here |
| Five upstream skills from mattpocock/skills: `diagnose`, `handoff`, `improve-codebase-architecture`, `prototype`, `tdd` | plain folders in `~/.agents/skills/`, listed in `~/.agents/.skill-lock.json` | no; since 2026-11-29 `improve-codebase-architecture` holds the two format files it links, which came from the deleted `grill-with-docs` |

## The rule

A skill is one folder. `SKILL.md` is the instruction, read end to end before
the first tool call; anything else in the folder supports it and is read only
when the instruction sends you there. Files beside a skill: `scripts/` for the
commands it runs, `briefs/` for Evernote note templates, `reference.md` for a
long lookup table.

Where a skill calls code that lives in another repo, that code keeps its own
README beside it and the skill names the command line only. Never restate the
code's design in the skill: the project README is the source and drifts first.

## The skills

| Skill | What it does | Detail and code |
|---|---|---|
| `brave-attach` | opens web pages in Chaehan's Brave, from Claude and opencode, and attaches a Selenium driver for browser automation | `scripts/` |
| `date-analysis` | a date recording into the Affinity note: the turning point, her feelings, the comparison with earlier dates, quotes with times | socrates `skills/date-analysis`, Dropbox Affinity folder |
| `evernote` | reads, writes, searches and appends Evernote notes by title through the Thrift CLI; one label keeps its place, its value follows it | `briefs/`, `scripts/` |
| `foyer-claim` | one PDF per provider from the day's scans, a patient page with each invoice and the total, filed in the claims folder | `scripts/` |
| `gmail-setup` | sends and reads Gmail, including the KUBS mailbox `chaehanso@korea.ac.kr`; re-consents OAuth | `scripts/`; `README.md` at the repo root |
| `grill-instruct` | asks one question at a time to write agent instruction or skill files without prediction-as-prior wording, and stress-tests a plan or design ("grill me") | — |
| `hanji` | reads and writes Hanji notes through the local `hanji` CLI and `hanji_note.py`, with images, tags and versions | `scripts/` |
| `itinerary-sync` | writes a booking's dates into `memory/travel.md`, `travelitinerary.csv` and the year's itinerary note in one pass | `scripts/`, socrates `memory/travel.md` |
| `kubs-deck` | builds, fixes and verifies the E01-E08 Keynote decks; deckcheck runs before any install | socrates session folders |
| `kubs-essay-grading` | grades the 35 percent essay round; the instructions live in socrates `skills/`, because they quote students' grades | socrates `docs/` |
| `kubs-grading` | team (65 percent) and solo assessment; the instructions live in socrates `skills/`, because they quote students' grades | Drive "KUBS DT Grading" |
| `kubs-mail` | reads the KUBS mailbox into a ranked list of what to attend, each row with its venue and registration link | `scripts/` |
| `kubs-printout` | session script PDF and run sheet PNG for the TA, sent over Signal | socrates printout files |
| `life-challenges` | the dated Life Challenges note; the instructions live in socrates `skills/`, the gate and scripts here | `scripts/`; socrates `projects/applecalendar`, `projects/omnifocus` |
| `life-overview` | the dated Life Overview; the instructions live in socrates `skills/`, the note gate and scripts here | `scripts/`; the same two adapters |
| `llm-smoke` | verifies LLM auth and connectivity end to end and reports which key source resolved | `scripts/` |
| `booking-confirmation-note` | a booking confirmation or receipt into an Evernote note with an itinerary card at the top | `email_shot.py`, `render_card.py` |
| `runbook` | runs a test-first runbook and ends in the one report the `report_check.py` gate accepts | `scripts/` |
| `sourcing` | provider comparison tables in `memory/src_*.md`: vendors, quotes, reply checks | `README.md` (the routing rule for `src_` files) |
| `stock-analysis` | scores AI, chip and robotics stocks 0-10 on cash, R&D, CEO, debt and outlook into the dated Hanji "Stock Review"; positions stay in socrates | `scripts/quotes.py` (Yahoo prices and accounts, the score), `reference.md` (listings, universe); socrates `memory/stocks.md` |
| `swim-workout-interview` | drills for a new swim workout into `config/course_config.yaml`, one date at a time | swim `AGENTS.md` (Drill entry) |
| `tax-return` | a yearly tax return, German or US, private or company: every line's entry beside last year's in Evernote, with a figure and a PDF; the instructions live in socrates `skills/`, because they name private records | socrates `skills/tax-return` (`returns/` one file per return, `scripts/`) |
| `update-swim-css` | a 200 m + 400 m swim test into CSS, its effort zones and `config/benchmark.yaml` | swim `config/benchmark.yaml`, `swim/AGENTS.md` |
| `vendor-bump` | rolls every consumer repo's pinned agentkit ref to a new tag | `scripts/` |
| `seoul-room` | weekly 33m2 rooms screened against the pool, floor, interior and rate criteria | socrates `skills/seoul-room` |
| `seoul-housing-sessions` | finds the opencode sessions about Seoul housing and marks which are deletable because memory already holds their figures | socrates `projects/session_sweep` |

The usage order, what to reach for first, is in the socrates repo's `docs/skills.md`.

## Commands

`agentkit/commands/<name>.md` holds a step the user triggers on a fixed input
(`/life`, `/slides`, `/grade-essay`, `/trip-note`, `/printout`, `/runsheet`,
`/deckprep`, `/compare-recent-swims`, `/grade-team`, `/gradebook`, `/latency-report`). A
skill is recognised from a request; a command is invoked by name. A command
that grows a judgement goes in the skill it belongs to.

## Links and publishing

These paths are symlinks into agentkit. Edit the source file, never the link.

- `~/.config/opencode/AGENTS.md` and `~/.config/opencode/agents/agentkit.md` → `agentkit/AGENTS.md` (the file every agent loads)
- `~/.agents/skills/<name>/` → `agentkit/skills/<name>/`
- `~/.config/opencode/commands/<name>.md` → `agentkit/commands/<name>.md`
- `~/.gemini/GEMINI.md` → `agentkit/gemini/GEMINI.md` (the import stub Antigravity and Gemini load)
- `~/.gemini/config/skills` → `~/.agents/skills` (Antigravity's skills)

A project's `.opencode/agents/*.md` is not linked and is edited in place. Cross-project skills, commands and rules live in agentkit; a project repo holds only its own workflow. agentkit is public, so a skill whose instructions quote Chaehan's private life or other people's data (grades, names) keeps its instructions in socrates `skills/<name>/`, linked with `ln -sfn ~/Software/Prototypes/socrates/skills/<name> ~/.agents/skills/<name>`; its scripts may stay in agentkit. Publish a skill with `ln -sfn ~/Software/Prototypes/agentkit/skills/<name> ~/.agents/skills/<name>` and a command with `ln -sfn ~/Software/Prototypes/agentkit/commands/<name>.md ~/.config/opencode/commands/<name>.md`. A command fits a step the user triggers on a fixed input; a skill fits a task the agent must recognize from a request.

## Where a new document goes

- The instruction a skill follows: its `SKILL.md`.
- A script or template the skill runs: beside that skill, in its `scripts/` or a
  named file.
- A routing rule or a lookup table too long for `SKILL.md`: a `README.md` or
  `reference.md` in the skill's folder, as `sourcing` does.
- The design of code a skill calls: that project's own `README.md`, in the repo
  the code lives in.
- A fact about Chaehan: `memory/` in socrates, in the topic file it belongs to.
- A rule that binds every agent: `RULES.md`, never a
  memory file and never a skill.
